"""三大强制前置受控证伪测试与五模块根治回归测试。

运行方式（Windows）：
python scripts/run_windows_pytest.py --log D:/DevCache/tmp/sirui/t0fp-clean-20261225/pytest_modular.log --timeout 300 -- research/t0_modular/tests/test_falsification_suite.py -v --tb=short --basetemp D:/DevCache/tmp/sirui/t0fp-clean-20261225/pytest
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from research.t0_modular.contracts import (
    ALL_MKT_90_SPOT_10_CASH,
    ALL_MKT_100_SPOT_0_CASH,
    CONCENTRATED_CAPACITY_BASKET,
    DECISION_CUTOFFS_NS_V5,
    DEV_MAX_DATE,
    FEE_ROUNDTRIP_BP,
    OPENING_ANCHOR_SLOT_V5_ID,
    OPENING_ANCHOR_SLOT_V5_NS,
    RuntimeInvocationLedger,
    RuntimeTheaterError,
    SampleIsolationError,
    SecurityCodeLeakError,
    Side,
    assert_dev_max_date,
    assert_zero_security_codes,
    student_t_finite_sample_z,
)
from research.t0_modular.m1_panel_clock import (
    STATE_CALM_VALID_ZERO,
    STATE_MISSING_OR_HALTED,
    detect_valid_two_sided_book,
    separate_calm_zero_from_missing,
    stratified_unbiased_subsample,
)
from research.t0_modular.m2_pure_prediction import (
    fit_group_weighted_ridge,
    fit_predict_segments_fold,
    fit_right_censored_km_prior,
    kaplan_meier_mean_with_right_censoring,
    signed_lcb,
)
from research.t0_modular.m3_exec_selector import (
    MissingPhiTableError,
    PassiveExecutionCalibration,
    StratifiedPhiTable,
    load_strict_v2_phi_table,
    select_microstructure_execution,
)
from research.t0_modular.m4_unified_ledger import (
    LedgerIntentOrder,
    build_concentrated_capacity_basket_weights,
    make_standard_portfolio_config,
    run_unified_t1_ledger,
)
from research.t0_modular.m5_microscope_and_falsification import (
    build_table1_paired_row,
    build_table2_bias_matrix,
    run_red_team_four_questions,
)
from research.t0_modular.track_a_factor_factory import (
    compute_sell_exhaustion_score_with_limit_ban,
    decompose_trait_and_surprise,
    unbind_multiplicative_factors,
)


def _make_synthetic_phi_table(global_phi: float = 0.973) -> StratifiedPhiTable:
    return StratifiedPhiTable(
        schema="synthetic.v2",
        source_path="in_memory",
        n_obs=403578,
        global_phi_p20=global_phi,
        board_fallback={"300": 0.96, "688": 0.98, "00": 0.97, "60": 0.975},
        cells={"300__calm__high": 0.915, "688__calm__high": 0.933, "300__calm__low": 0.992},
        tercile_edges_by_board={"300": (10.0, 25.0), "688": (10.0, 25.0), "00": (8.0, 20.0), "60": (8.0, 20.0)},
    )


def test_093505_slot_and_boundaries() -> None:
    """校验 v5 19 槽位中 09:35:05 黄金早盘锚点位置严格单调且样本墙生效。"""
    assert len(DECISION_CUTOFFS_NS_V5) == 19
    assert DECISION_CUTOFFS_NS_V5[OPENING_ANCHOR_SLOT_V5_ID] == OPENING_ANCHOR_SLOT_V5_NS
    assert DECISION_CUTOFFS_NS_V5[1] < OPENING_ANCHOR_SLOT_V5_NS < DECISION_CUTOFFS_NS_V5[3]
    with pytest.raises(SampleIsolationError):
        assert_dev_max_date(["2025-09-30", "2025-10-08"], max_allowed=DEV_MAX_DATE)
    with pytest.raises(SecurityCodeLeakError):
        assert_zero_security_codes({"note": "stock 300750 triggered"})
    # 非证券代码的正常小数与金额不受误拦
    assert_zero_security_codes({"net_bp": 12.3456, "date": "2024-05-14", "count": 16621})


def test_student_t_monotonic_and_signed_negative_lcb() -> None:
    """校验小样本 z_eff 严格更严且负期望 LCB 绝不被截零或翻正。"""
    z_15 = student_t_finite_sample_z(15, n_comparisons=6)
    z_60 = student_t_finite_sample_z(60, n_comparisons=6)
    z_250 = student_t_finite_sample_z(250, n_comparisons=6)
    assert z_15 > z_60 > z_250 > 2.30
    # 负均值必须得到更负的 LCB，禁止出现 abs(mu) 或 floor(0)
    assert signed_lcb(-5.0, 3.0, 2.0) == pytest.approx(-11.0)
    assert signed_lcb(-0.5, 2.0, 2.0) == pytest.approx(-4.5)


def test_unbiased_stratified_subsample_preserves_tail_boards() -> None:
    """校验分层 linspace 抽样不会截断排在面板末尾的创业板(300)和科创板(688)。"""
    n_per_day = 1800
    days = np.repeat(np.arange(5), n_per_day)
    # 模拟按股票代码排序：前 60% 为主板(0/2)，后 40% 为创业板/科创板(3/1)
    boards_day = np.concatenate([
        np.full(540, 0),
        np.full(540, 2),
        np.full(360, 3),
        np.full(360, 1),
    ])
    boards = np.tile(boards_day, 5)
    t_ns = np.full(len(days), OPENING_ANCHOR_SLOT_V5_NS, dtype=np.int64)
    idx = np.arange(len(days), dtype=np.int64)
    # 故意设置 cap 使 len/cap 处于 (1, 2) 区间（旧整除步长 step=1 会完全砍光末尾 3/1）
    cap = 5000
    picked = stratified_unbiased_subsample(idx, days, boards, t_ns, max_rows=cap)
    assert len(picked) == cap
    for b_id, expected_share in ((0, 0.30), (2, 0.30), (3, 0.20), (1, 0.20)):
        got_share = float(np.mean(boards[picked] == b_id))
        assert abs(got_share - expected_share) < 0.005, f"板块 {b_id} 占比偏差过大: {got_share:.4f} vs {expected_share:.4f}"


def test_km_right_censoring_increases_with_unresolved_streaks() -> None:
    """校验真实右删失 KM 保留未开板样本而非丢弃，尾损估计严格大于忽略删失的均值。"""
    dur = np.array([100.0, 150.0, 200.0, 300.0, 500.0, 500.0])
    ev_all_obs = np.ones(6, dtype=bool)
    ev_with_cens = np.array([True, True, True, True, False, False])
    m_all = kaplan_meier_mean_with_right_censoring(dur, ev_all_obs)
    m_cens = kaplan_meier_mean_with_right_censoring(dur, ev_with_cens)
    assert m_cens >= m_all

    # 跨折防火墙：未成熟样本（发生在训练折 [7,8,9,10] 内、结算日在预测折 [20,21,22,23]）不得读未来值并计入删失
    prior = fit_right_censored_km_prior(
        day_idx=np.array([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 7, 8, 9, 10]),
        settle_day_idx=np.array([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 10, 20, 21, 22, 23]),
        is_locked=np.ones(15, dtype=bool),
        cutoff_limit_ret_bp=np.zeros(15),
        realized_ret_bp=np.array([-200.0] * 11 + [float("nan")] * 4),
        board_labels=["创业板"] * 15,
        fold_start_day_idx=12,
        purge_days=1,
        min_obs=5,
    )
    assert prior.n_censored_by_board["创业板"] == 4
    assert prior.prior_by_board_bp["创业板"] >= 200.0


def test_group_weighted_ridge_clone_invariance() -> None:
    """校验 5 个共线克隆特征不会稀释 L2 正则化。"""
    rng = np.random.default_rng(7)
    x1 = rng.normal(size=(300, 1))
    x2 = rng.normal(size=(300, 1))
    y = 2.0 * x1[:, 0] + 1.5 * x2[:, 0] + rng.normal(scale=0.3, size=300)
    m_clean = fit_group_weighted_ridge(np.hstack([x1, x2]), y, alpha_base=50.0)
    # 复制 4 个 x1 克隆，总 5 个完全相同的 x1
    m_cloned = fit_group_weighted_ridge(np.hstack([x1, x1, x1, x1, x1, x2]), y, alpha_base=50.0)
    sum_cloned_w = float(np.sum(m_cloned.coef[:5]))
    assert abs(sum_cloned_w - float(m_clean.coef[0])) < 0.05
    assert abs(float(m_cloned.coef[5]) - float(m_clean.coef[1])) < 0.05


def test_missing_v2_phi_table_fails_closed(tmp_path: Path) -> None:
    """严禁在缺失 v2 stratified_phi_table 时静默回退 0.70。"""
    v1_file = tmp_path / "v1.json"
    v1_file.write_text(json.dumps({"schema": "v1", "r7_by_market_board": {}}), encoding="utf-8")
    with pytest.raises(MissingPhiTableError):
        load_strict_v2_phi_table(v1_file)


def test_synthetic_oracle_injection() -> None:
    """证伪测试 1：在末尾 300/688 板块注入精确 +60bp 信号，断言解析盈亏零误差与双模式对称。"""
    ledger_rt = RuntimeInvocationLedger()
    phi_tbl = _make_synthetic_phi_table()
    # 末尾 300/688 股票注入精确 +60bp 纯中价毛利，开盘点差 8bp，被动平仓 2bp，税费 6.8bp
    dates = ["2024-05-14", "2024-05-15"]
    orders: list[LedgerIntentOrder] = []
    oid = 1
    for d in dates:
        for code_idx, b_lbl in ((1800, "创业板"), (1900, "科创板")):
            # 主动扫单验证解析真值：60.0 - 4.0(半点差) - 2.0(平仓) - 6.8(税费) = 47.20 bp
            orders.append(
                LedgerIntentOrder(
                    order_id=oid,
                    date=d,
                    decision_ns=OPENING_ANCHOR_SLOT_V5_NS,
                    code_idx=code_idx,
                    board_label=b_lbl,
                    side=Side.BUY_FIRST,
                    notional_rmb=100_000.0,
                    mid_px=40.0,
                    limit_up_px=48.0,
                    limit_down_px=32.0,
                    expected_net_edge_bp=47.20,
                    realized_mid_gross_bp=60.0,
                    entry_slip_bp=4.0,
                    exit_slip_bp=2.0,
                    fee_bp=FEE_ROUNDTRIP_BP,
                )
            )
            oid += 1

    base_w = {1800: 0.5, 1900: 0.5}
    cfg_f0 = make_standard_portfolio_config(ALL_MKT_90_SPOT_10_CASH, f_fut=0.0)
    cfg_f1 = make_standard_portfolio_config(ALL_MKT_90_SPOT_10_CASH, f_fut=0.10)
    res_f0 = run_unified_t1_ledger(orders=orders, dates=dates, base_weights=base_w, config=cfg_f0, runtime_ledger=ledger_rt)
    res_f1 = run_unified_t1_ledger(orders=orders, dates=dates, base_weights=base_w, config=cfg_f1, runtime_ledger=ledger_rt)

    # 两笔每日 10 万，整户 1 亿 -> 单日精确 (2 * 100000 * 47.20e-4 / 1e8) * 1e4 = 0.0944 bp/d
    expected_daily_bp = 0.0944
    assert res_f0.max_conservation_err_rmb < 1e-6
    assert abs(res_f0.mean_pure_t0_net_bp - expected_daily_bp) < 1e-8
    # 同现金缓冲下 f_fut=0.0 与 f_fut=0.10 日内 T0 交易行为完全对称，绝不偷改 buy_first 权限
    assert len(res_f0.settled_trades) == 4
    assert len(res_f1.settled_trades) == 4
    assert abs(res_f0.mean_pure_t0_net_bp - res_f1.mean_pure_t0_net_bp) < 1e-8

    # 100% 现货 + 0 现金：纯买先自然因 free_cash==0 被拒单，而非靠暗中篡改权限开关
    cfg_0cash = make_standard_portfolio_config(ALL_MKT_100_SPOT_0_CASH, f_fut=0.0)
    res_0cash = run_unified_t1_ledger(orders=orders, dates=dates, base_weights=base_w, config=cfg_0cash)
    assert len(res_0cash.settled_trades) == 0
    assert res_0cash.cash_reject_count == 4

    # 检查 M3 对宽点差(3跳)被动挂单优于主动扫单且未双扣全开盘点差
    dec = select_microstructure_execution(
        side=Side.BUY_FIRST,
        board_code="300",
        mid_px=15.0,
        bid1_px=14.98,
        ask1_px=15.01,  # 3 跳 = 20bp
        seg_lcb_bp=(8.0, 12.0, 15.0, 5.0),
        hazard_prob=0.002,
        expected_tail_loss_bp=200.0,
        prior_sigma_bp=30.0,
        phi_table=phi_tbl,
        runtime_ledger=ledger_rt,
    )
    assert dec.entry_cost_bp < 20.0
    assert ledger_rt.counts["stratified_phi_table"] == 1


def test_placebo_label_shuffle_and_poison_gate() -> None:
    """证伪测试 2：跨日置乱标签归零；故意注入前视特征必须被显著相关性门禁捕获。"""
    rng = np.random.default_rng(20261225)
    n_days = 40
    n_per_day = 80
    n = n_days * n_per_day
    days = np.repeat(np.arange(n_days), n_per_day)
    x = rng.normal(size=(n, 6))
    # 真实信号仅在未置乱下存在，跨日打乱后应趋近 0
    true_y = (25.0 * x[:, 0] + rng.normal(scale=40.0, size=n))
    perm_days = rng.permutation(n_days)
    y_placebo = np.empty_like(true_y)
    for d in range(n_days):
        y_placebo[d * n_per_day : (d + 1) * n_per_day] = true_y[
            perm_days[d] * n_per_day : (perm_days[d] + 1) * n_per_day
        ]

    y_seg = np.column_stack([y_placebo * 0.25] * 4)
    sig = np.full(n, 40.0)
    km = fit_right_censored_km_prior(
        day_idx=np.arange(15),
        settle_day_idx=np.arange(15),
        is_locked=np.ones(15, dtype=bool),
        cutoff_limit_ret_bp=np.zeros(15),
        realized_ret_bp=np.full(15, -180.0),
        board_labels=["深主板"] * 15,
        fold_start_day_idx=20,
    )
    tr = days < 20
    va = (days >= 20) & (days < 30)
    te = days >= 30
    pkt = fit_predict_segments_fold(
        model_slot="opening_anchor",
        x_train=x[tr],
        y_seg_train_bp=y_seg[tr],
        sigma_train_bp=sig[tr],
        x_val=x[va],
        y_seg_val_bp=y_seg[va],
        sigma_val_bp=sig[va],
        day_val=days[va],
        x_test=x[te],
        sigma_test_bp=sig[te],
        day_test=days[te],
        km_prior=km,
        test_board_labels=["创业板"] * int(np.sum(te)),
    )
    # 置乱安慰剂预测均值不应出现虚假高毛利
    assert abs(float(np.mean(pkt.segment_mean_bp.sum(axis=1)))) < 8.0
    # 前视投毒自检：若特征等于未来标签，验证红队控制测试必然检出极强残差相关性
    poison_x = np.column_stack([true_y, x[:, 1:]])
    ctrl = rng.normal(size=(n, 4))
    rt = run_red_team_four_questions(
        dates=[f"2024-05-{(d % 28) + 1:02d}" for d in days[te]],
        daily_net_bp=[1.0] * int(np.sum(te)),
        daily_stressed_net_bp=[0.5] * int(np.sum(te)),
        passive_full_denom_bp=1.0,
        active_sweep_full_denom_bp=0.5,
        signal_scores=poison_x[te, 0],
        realized_gross_bp=true_y[te],
        control_matrix=ctrl[te],
    )
    assert rt["q4_simple_attribute_control"]["residual_pearson_corr"] > 0.99


def test_runtime_anti_theater_invocations() -> None:
    """证伪测试 3：运行时防假标定调用次数断言（0 调用或退化常数必须直接报错）。"""
    rt_bad = RuntimeInvocationLedger()
    with pytest.raises(RuntimeTheaterError):
        rt_bad.assert_active(["stratified_phi_table"])

    rt_const = RuntimeInvocationLedger()
    for _ in range(10):
        rt_const.record("stratified_phi_table", 0.70)
    with pytest.raises(RuntimeTheaterError):
        rt_const.assert_active(["stratified_phi_table"], require_non_constant=["stratified_phi_table"])

    # 真实跑完 M2 + M3 + M4 闭环后，所有关键组件调用计数 > 0 且非常数
    rt_ok = RuntimeInvocationLedger()
    phi_tbl = _make_synthetic_phi_table()
    for board_c, s_abs in (("300", 30.0), ("688", 35.0), ("300", 5.0)):
        phi_tbl.lookup(board_code=board_c, side=Side.BUY_FIRST, flow_regime="calm", signal_strength_abs_bp=s_abs, runtime_ledger=rt_ok)

    km = fit_right_censored_km_prior(
        day_idx=np.arange(25),
        settle_day_idx=np.arange(25),
        is_locked=np.ones(25, dtype=bool),
        cutoff_limit_ret_bp=np.zeros(25),
        realized_ret_bp=np.array([-150.0] * 12 + [-320.0] * 13),
        board_labels=["深主板"] * 12 + ["创业板"] * 13,
        fold_start_day_idx=30,
    )
    rng = np.random.default_rng(1)
    fit_predict_segments_fold(
        model_slot="opening_anchor",
        x_train=rng.normal(size=(200, 3)),
        y_seg_train_bp=rng.normal(scale=10.0, size=(200, 4)),
        sigma_train_bp=np.full(200, 30.0),
        x_val=rng.normal(size=(100, 3)),
        y_seg_val_bp=rng.normal(scale=10.0, size=(100, 4)),
        sigma_val_bp=np.full(100, 30.0),
        day_val=np.repeat(np.arange(10), 10),
        x_test=rng.normal(size=(50, 3)),
        sigma_test_bp=np.full(50, 30.0),
        day_test=np.repeat(np.arange(5), 10),
        km_prior=km,
        test_board_labels=["深主板"] * 25 + ["创业板"] * 25,
        runtime_ledger=rt_ok,
    )
    sell_order = LedgerIntentOrder(
        order_id=1, date="2024-05-14", decision_ns=OPENING_ANCHOR_SLOT_V5_NS, code_idx=1,
        board_label="创业板", side=Side.SELL_FIRST, notional_rmb=50_000.0, mid_px=25.0,
        limit_up_px=30.0, limit_down_px=20.0, expected_net_edge_bp=12.0, realized_mid_gross_bp=25.0,
        entry_slip_bp=3.0, exit_slip_bp=2.0,
    )
    sell_order2 = LedgerIntentOrder(
        order_id=2, date="2024-05-14", decision_ns=OPENING_ANCHOR_SLOT_V5_NS + 120 * 60_000_000_000, code_idx=2,
        board_label="创业板", side=Side.SELL_FIRST, notional_rmb=50_000.0, mid_px=25.0,
        limit_up_px=30.0, limit_down_px=20.0, expected_net_edge_bp=12.0, realized_mid_gross_bp=25.0,
        entry_slip_bp=3.0, exit_slip_bp=2.0,
    )
    run_unified_t1_ledger(
        orders=[sell_order, sell_order2],
        dates=["2024-05-14"],
        base_weights={1: 0.5, 2: 0.5},
        config=make_standard_portfolio_config(CONCENTRATED_CAPACITY_BASKET, f_fut=0.1),
        runtime_ledger=rt_ok,
    )
    rt_ok.assert_active(
        ["stratified_phi_table", "post_selection_shrinkage", "km_right_censored_hazard", "bellman_segment_lcb", "t1_shadow_price_lambda"],
        require_non_constant=["stratified_phi_table", "t1_shadow_price_lambda"],
    )


def test_internal_netting_and_track_a_factories() -> None:
    """校验逐股跨向内生对冲、平静零态分离、代数解绑、股性/惊奇度分解与近涨停禁卖。"""
    # 1. 内生对冲：买先在途后遇卖先信号直接平今对冲，不消耗额外涨停准备金
    o_buy = LedgerIntentOrder(
        order_id=1, date="2024-05-14", decision_ns=OPENING_ANCHOR_SLOT_V5_NS, code_idx=10,
        board_label="深主板", side=Side.BUY_FIRST, notional_rmb=100_000.0, mid_px=20.0,
        limit_up_px=22.0, limit_down_px=18.0, expected_net_edge_bp=15.0, realized_mid_gross_bp=25.0,
        entry_slip_bp=2.0, exit_slip_bp=2.0, exit_ns=OPENING_ANCHOR_SLOT_V5_NS + 30 * 60_000_000_000,
    )
    o_sell = LedgerIntentOrder(
        order_id=2, date="2024-05-14", decision_ns=OPENING_ANCHOR_SLOT_V5_NS + 60_000_000_000, code_idx=10,
        board_label="深主板", side=Side.SELL_FIRST, notional_rmb=100_000.0, mid_px=20.0,
        limit_up_px=22.0, limit_down_px=18.0, expected_net_edge_bp=15.0, realized_mid_gross_bp=20.0,
        entry_slip_bp=2.0, exit_slip_bp=2.0,
    )
    res = run_unified_t1_ledger(
        orders=[o_buy, o_sell], dates=["2024-05-14"], base_weights={10: 1.0},
        config=make_standard_portfolio_config(ALL_MKT_90_SPOT_10_CASH, f_fut=0.0, enable_internal_netting=True),
    )
    assert res.internal_netting_count == 1
    assert res.settled_trades[1].is_internal_netting is True
    row1 = build_table1_paired_row("test", res, scope_label="1d")
    tbl2 = build_table2_bias_matrix(res.settled_trades, n_days=1)
    assert row1["n_trades"] == 2
    assert len(tbl2["by_side"]) == 2

    # 2. 平静零态 vs 缺数分离
    x_raw = np.array([[np.nan, 1.0], [np.nan, np.nan]], dtype=np.float32)
    xc, mask = separate_calm_zero_from_missing(
        x_raw, np.array([False, True]), np.array([True, False]), sparse_event_col_indices=[0]
    )
    assert xc[0, 0] == 0.0 and mask[0, 0] == STATE_CALM_VALID_ZERO
    assert np.isnan(xc[1, 0]) and mask[1, 0] == STATE_MISSING_OR_HALTED

    # 3. 乘积代数解绑 & 股性/惊奇度 & 近涨停禁卖
    ub = unbind_multiplicative_factors(np.array([2.0, 4.0]), {"f91": np.array([6.0, 20.0])})
    np.testing.assert_allclose(ub.features[:, 0], np.array([3.0, 5.0]), atol=1e-6)
    tr, sur = decompose_trait_and_surprise(
        np.array([1.0, 2.0, 3.0, 4.0, 5.0, 10.0]),
        np.arange(6), np.zeros(6, dtype=np.int64), np.zeros(6, dtype=np.int64),
        lookback_days=20, min_hist_days=5,
    )
    assert np.isnan(tr[4]) and tr[5] == pytest.approx(3.0) and sur[5] == pytest.approx(7.0)
    _, ban = compute_sell_exhaustion_score_with_limit_ban(
        upper_wick_ratio=np.array([0.8, 0.8]),
        retest_fail_count=np.array([2.0, 2.0]),
        large_buy_decay=np.array([1.0, 1.0]),
        sector_limit_up_breadth_drop=np.array([0.5, 0.5]),
        mid_px=np.array([10.95, 10.0]),
        limit_up_px=np.array([11.0, 11.0]),
        min_dist_to_limit_up_bp=150.0,
    )
    assert bool(ban[0]) is True and bool(ban[1]) is False

    # 4. 集中容量底仓权重和为 1 且严格排除高锁板低价股
    bw = build_concentrated_capacity_basket_weights(
        code_indices=np.arange(500),
        prior_vol_bp=np.full(500, 180.0),
        prior_depth_rmb=np.full(500, 500_000.0),
        prior_mid_px=np.concatenate([np.full(100, 2.5), np.full(400, 30.0)]),
        prior_lock_rate=np.full(500, 0.01),
        top_k=350,
    )
    assert len(bw) == 350
    assert abs(sum(bw.values()) - 1.0) < 1e-9
    assert 0 not in bw  # 低价高跳负股(2.5元)被自动排在 350 名之外


def test_internal_netting_releases_cash_exactly_once_and_demean_strips_drift() -> None:
    """验证提前跨向内生对冲不双倍释放资金，且截面去均值剥离大盘漂移。"""
    from research.t0_modular.m2_pure_prediction import demean_by_day_and_slot, fit_post_selection_shrinkage

    o1 = LedgerIntentOrder(
        order_id=1, date="2024-05-14", decision_ns=OPENING_ANCHOR_SLOT_V5_NS, code_idx=10,
        board_label="创业板", side=Side.BUY_FIRST, notional_rmb=100_000.0, mid_px=30.0,
        limit_up_px=36.0, limit_down_px=24.0, expected_net_edge_bp=20.0, realized_mid_gross_bp=30.0,
        entry_slip_bp=2.0, exit_slip_bp=2.0, exit_ns=OPENING_ANCHOR_SLOT_V5_NS + 60 * 60_000_000_000,
    )
    o2 = LedgerIntentOrder(
        order_id=2, date="2024-05-14", decision_ns=OPENING_ANCHOR_SLOT_V5_NS + 5 * 60_000_000_000, code_idx=10,
        board_label="创业板", side=Side.SELL_FIRST, notional_rmb=100_000.0, mid_px=30.0,
        limit_up_px=36.0, limit_down_px=24.0, expected_net_edge_bp=20.0, realized_mid_gross_bp=20.0,
        entry_slip_bp=2.0, exit_slip_bp=2.0,
    )
    # 晚于 o1 计划退出时刻的第三笔卖先不应触发内生对冲（o1 应已到期自动结清）
    o3 = LedgerIntentOrder(
        order_id=3, date="2024-05-14", decision_ns=OPENING_ANCHOR_SLOT_V5_NS + 65 * 60_000_000_000, code_idx=10,
        board_label="创业板", side=Side.SELL_FIRST, notional_rmb=100_000.0, mid_px=30.0,
        limit_up_px=36.0, limit_down_px=24.0, expected_net_edge_bp=20.0, realized_mid_gross_bp=15.0,
        entry_slip_bp=2.0, exit_slip_bp=2.0,
    )
    res = run_unified_t1_ledger(
        orders=[o1, o2, o3], dates=["2024-05-14"], base_weights={10: 1.0},
        config=make_standard_portfolio_config(ALL_MKT_90_SPOT_10_CASH, f_fut=0.0, enable_internal_netting=True),
    )
    assert res.internal_netting_count == 1
    assert res.settled_trades[1].is_internal_netting is True
    assert res.settled_trades[2].is_internal_netting is False
    assert res.max_conservation_err_rmb < 1e-6

    # 截面去均值：注入每日 +50bp 共同大盘漂移后必须完全归零
    raw_y = np.array([50.0, 60.0, 40.0, -30.0, -20.0, -40.0])
    d_idx = np.array([0, 0, 0, 1, 1, 1])
    dm = demean_by_day_and_slot(raw_y, d_idx)
    np.testing.assert_allclose(dm, np.array([0.0, 10.0, -10.0, 0.0, 10.0, -10.0]), atol=1e-12)

    # 分桶 HAC SE：尾部高噪声桶的标准误应明显大于中间低噪声桶
    rng = np.random.default_rng(123)
    p = rng.normal(size=1000)
    d = np.repeat(np.arange(20), 50)
    noise_scale = np.where(np.abs(p) > 1.2, 80.0, 8.0)
    y_het = 10.0 * p + rng.normal(scale=noise_scale)
    cal = fit_post_selection_shrinkage(p, y_het, d, n_buckets=5)
    assert len(cal.bucket_se_daily) == 5
    assert cal.bucket_se_daily[-1] > cal.bucket_se_daily[2] * 1.5


def test_longitudinal_horizon_identity_and_dynamic_pit_weights() -> None:
    """校验方差可加累积 LCB 期限选择、M3/M4 纵向同尺对齐与跨折动态 PIT 底仓权重。"""
    from research.t0_modular.track_a_factor_factory import compute_causal_stock_slot_sigma_bp

    rng = np.random.default_rng(99)
    n_tr, n_va, n_te = 400, 200, 60
    x_tr = rng.normal(size=(n_tr, 2))
    x_va = rng.normal(size=(n_va, 2))
    x_te = rng.normal(size=(n_te, 2))
    # 首段有强信号且噪声低，后三段均值为 0 且噪声巨大 -> 方差可加累积 LCB 必须选 h*=0 (5m)
    y_tr = np.column_stack([
        35.0 * x_tr[:, 0] + rng.normal(scale=2.0, size=n_tr),
        rng.normal(scale=80.0, size=n_tr),
        rng.normal(scale=120.0, size=n_tr),
        rng.normal(scale=180.0, size=n_tr),
    ])
    y_va = np.column_stack([
        35.0 * x_va[:, 0] + rng.normal(scale=2.0, size=n_va),
        rng.normal(scale=80.0, size=n_va),
        rng.normal(scale=120.0, size=n_va),
        rng.normal(scale=180.0, size=n_va),
    ])
    km = fit_right_censored_km_prior(
        day_idx=np.arange(12),
        settle_day_idx=np.arange(12),
        is_locked=np.ones(12, dtype=bool),
        cutoff_limit_ret_bp=np.zeros(12),
        realized_ret_bp=np.full(12, -180.0),
        board_labels=["深主板"] * 12,
        fold_start_day_idx=20,
    )
    pkt = fit_predict_segments_fold(
        model_slot="opening_anchor",
        x_train=x_tr,
        y_seg_train_bp=y_tr,
        sigma_train_bp=np.full(n_tr, 30.0),
        x_val=x_va,
        y_seg_val_bp=y_va,
        sigma_val_bp=np.full(n_va, 30.0),
        day_val=np.repeat(np.arange(20), 10),
        x_test=x_te,
        sigma_test_bp=np.full(n_te, 30.0),
        day_test=np.repeat(np.arange(6), 10),
        km_prior=km,
        test_board_labels=["深主板"] * n_te,
        enforce_cross_sectional_demean=False,
    )
    assert pkt.segment_se_bp.shape == (n_te, 4)
    assert pkt.cum_lcb_by_horizon_bp.shape == (n_te, 4)
    assert int(np.sum(pkt.optimal_horizon_idx == 0)) >= n_te // 2

    # 显式传入 optimal_gross_lcb_bp 与 M3 对齐
    phi_tbl = _make_synthetic_phi_table()
    ex_opt = select_microstructure_execution(
        side=Side.BUY_FIRST,
        board_code="00",
        mid_px=20.0,
        bid1_px=19.99,
        ask1_px=20.00,
        seg_lcb_bp=(40.0, -50.0, -50.0, -50.0),
        hazard_prob=0.001,
        expected_tail_loss_bp=180.0,
        prior_sigma_bp=30.0,
        phi_table=phi_tbl,
        optimal_gross_lcb_bp=40.0,
        force_active_sweep=True,
    )
    assert ex_opt.expected_net_edge_bp > 20.0

    # 跨折动态 PIT 底仓权重：第 1 日仅持 code 1（卖先成交），第 2 日切换为仅持 code 2（code 1 卖先拒单、code 2 成交）
    o_d1_c1 = LedgerIntentOrder(
        order_id=1, date="2024-05-14", decision_ns=OPENING_ANCHOR_SLOT_V5_NS, code_idx=1,
        board_label="创业板", side=Side.SELL_FIRST, notional_rmb=50_000.0, mid_px=30.0,
        limit_up_px=36.0, limit_down_px=24.0, expected_net_edge_bp=20.0, realized_mid_gross_bp=30.0,
        entry_slip_bp=2.0, exit_slip_bp=2.0,
    )
    o_d2_c1 = LedgerIntentOrder(
        order_id=2, date="2024-05-15", decision_ns=OPENING_ANCHOR_SLOT_V5_NS, code_idx=1,
        board_label="创业板", side=Side.SELL_FIRST, notional_rmb=50_000.0, mid_px=30.0,
        limit_up_px=36.0, limit_down_px=24.0, expected_net_edge_bp=20.0, realized_mid_gross_bp=30.0,
        entry_slip_bp=2.0, exit_slip_bp=2.0,
    )
    o_d2_c2 = LedgerIntentOrder(
        order_id=3, date="2024-05-15", decision_ns=OPENING_ANCHOR_SLOT_V5_NS, code_idx=2,
        board_label="创业板", side=Side.SELL_FIRST, notional_rmb=50_000.0, mid_px=30.0,
        limit_up_px=36.0, limit_down_px=24.0, expected_net_edge_bp=20.0, realized_mid_gross_bp=30.0,
        entry_slip_bp=2.0, exit_slip_bp=2.0,
    )
    res_dyn = run_unified_t1_ledger(
        orders=[o_d1_c1, o_d2_c1, o_d2_c2],
        dates=["2024-05-14", "2024-05-15"],
        base_weights={1: 1.0},
        base_weights_by_date={"2024-05-14": {1: 1.0}, "2024-05-15": {2: 1.0}},
        config=make_standard_portfolio_config(ALL_MKT_90_SPOT_10_CASH, f_fut=0.0),
    )
    assert [t.order_id for t in res_dyn.settled_trades] == [1, 3]
    assert res_dyn.inventory_reject_count == 1
    assert res_dyn.max_conservation_err_rmb < 1e-6

    # 因果事前波动率无前视且落在合法区间
    sig_out = compute_causal_stock_slot_sigma_bp(
        np.array([20.0, 20.0, 20.0, 20.0, 20.0, 500.0]),
        np.arange(6),
        np.zeros(6, dtype=np.int64),
        np.zeros(6, dtype=np.int64),
        np.zeros(6, dtype=np.int64),
    )
    assert len(sig_out) == 6 and 8.0 <= float(sig_out[5]) <= 250.0
    # 第 5 日的值不得受自身 500bp 影响（与把第 5 日改成 0bp 的结果一致）
    sig_alt = compute_causal_stock_slot_sigma_bp(
        np.array([20.0, 20.0, 20.0, 20.0, 20.0, 0.0]),
        np.arange(6),
        np.zeros(6, dtype=np.int64),
        np.zeros(6, dtype=np.int64),
        np.zeros(6, dtype=np.int64),
    )
    assert float(sig_out[5]) == pytest.approx(float(sig_alt[5]))


def test_audit_regressions_netting_split_locked_freeze_passive_and_nan_ridge() -> None:
    """回归覆盖：T+1 老仓对称校验、内生对冲截断零双计、锁板禁盘中释放、被动 p_fill 纵向一致、分块 NaN 感知岭回归。"""
    from research.t0_modular.m2_pure_prediction import fit_group_weighted_ridge_multi

    # 1a. BUY_FIRST with 0 old inventory must be rejected (symmetric A-share T+1 constraint)
    o_buy_no_inv = LedgerIntentOrder(
        order_id=100, date="2024-05-14", decision_ns=OPENING_ANCHOR_SLOT_V5_NS, code_idx=10,
        board_label="创业板", side=Side.BUY_FIRST, notional_rmb=30_000.0, mid_px=30.0,
        limit_up_px=36.0, limit_down_px=24.0, expected_net_edge_bp=20.0, realized_mid_gross_bp=30.0,
        entry_slip_bp=2.0, exit_slip_bp=2.0, exit_ns=OPENING_ANCHOR_SLOT_V5_NS + 60 * 60_000_000_000,
    )
    res_no_inv = run_unified_t1_ledger(
        orders=[o_buy_no_inv], dates=["2024-05-14"], base_weights={99: 1.0},
        config=make_standard_portfolio_config(ALL_MKT_90_SPOT_10_CASH, f_fut=0.0, enable_internal_netting=True),
    )
    assert len(res_no_inv.settled_trades) == 0
    assert res_no_inv.inventory_reject_count == 1
    assert res_no_inv.max_conservation_err_rmb < 1e-6

    # 1b. With exactly 30k old inventory on code 10, o_buy_open (30k) fills and consumes old inventory;
    #     o_sell_oversize (50k) nets 30k (truncated to [t1, t2], single roundtrip fee) and rejects 20k residual.
    o_buy_open = LedgerIntentOrder(
        order_id=1, date="2024-05-14", decision_ns=OPENING_ANCHOR_SLOT_V5_NS, code_idx=10,
        board_label="创业板", side=Side.BUY_FIRST, notional_rmb=30_000.0, mid_px=30.0,
        limit_up_px=36.0, limit_down_px=24.0, expected_net_edge_bp=20.0, realized_mid_gross_bp=30.0,
        entry_slip_bp=2.0, exit_slip_bp=2.0, exit_ns=OPENING_ANCHOR_SLOT_V5_NS + 60 * 60_000_000_000,
    )
    o_sell_oversize = LedgerIntentOrder(
        order_id=2, date="2024-05-14", decision_ns=OPENING_ANCHOR_SLOT_V5_NS + 60_000_000_000, code_idx=10,
        board_label="创业板", side=Side.SELL_FIRST, notional_rmb=50_000.0, mid_px=30.3,
        limit_up_px=36.0, limit_down_px=24.0, expected_net_edge_bp=20.0, realized_mid_gross_bp=20.0,
        entry_slip_bp=2.0, exit_slip_bp=2.0,
    )
    w_c10 = 30_000.0 / 90_000_000.0
    res_split = run_unified_t1_ledger(
        orders=[o_buy_open, o_sell_oversize], dates=["2024-05-14"], base_weights={10: w_c10, 99: 1.0 - w_c10},
        config=make_standard_portfolio_config(ALL_MKT_90_SPOT_10_CASH, f_fut=0.0, enable_internal_netting=True),
    )
    assert res_split.settled_trades[0].notional_rmb == pytest.approx(30_000.0)
    assert res_split.settled_trades[0].gross_mid_bp == pytest.approx(100.0, abs=1e-6)  # truncated 30.0 -> 30.3
    assert res_split.settled_trades[1].notional_rmb == pytest.approx(30_000.0)
    assert res_split.settled_trades[1].gross_mid_bp == pytest.approx(0.0, abs=1e-9)
    assert (res_split.settled_trades[0].fee_bp + res_split.settled_trades[1].fee_bp) == pytest.approx(FEE_ROUNDTRIP_BP, abs=1e-9)
    assert res_split.inventory_reject_count == 1
    assert res_split.max_conservation_err_rmb < 1e-6

    # 2. M3/M4 被动挂单纵向同尺：含 (1 - p_fill) * extra_latency_slip_bp
    phi_tbl = _make_synthetic_phi_table()
    pdec = select_microstructure_execution(
        side=Side.BUY_FIRST, board_code="300", mid_px=15.0, bid1_px=14.98, ask1_px=15.01,
        seg_lcb_bp=(10.0, 10.0, 10.0, 10.0), hazard_prob=0.0, expected_tail_loss_bp=0.0,
        prior_sigma_bp=30.0, phi_table=phi_tbl, extra_latency_slip_bp=2.5,
        optimal_gross_lcb_bp=40.0, flow_regime="active",
    )
    assert pdec.action.value == "passive_post_1l"
    pf = pdec.expected_fill_prob
    reconstructed_net = pf * (40.0 - pdec.exit_cost_bp - FEE_ROUNDTRIP_BP) - pdec.entry_cost_bp
    assert reconstructed_net == pytest.approx(pdec.expected_net_edge_bp, abs=1e-9)

    # 3. 分块 NaN 感知岭回归：缺失 NaN 不得拉偏有限观测均值，分块 float32 预测精度一致
    rng = np.random.default_rng(77)
    x_clean = rng.normal(loc=10.0, scale=2.0, size=(1200, 4)).astype(np.float32)
    y_multi = np.column_stack([2.0 * x_clean[:, 0] - x_clean[:, 1], -x_clean[:, 0] + 3.0 * x_clean[:, 2]])
    x_nan = x_clean.copy()
    x_nan[:200, 0] = np.nan
    models = fit_group_weighted_ridge_multi(x_nan, y_multi, alpha_base=1.0, chunk_rows=256)
    assert abs(float(models[0].col_means[0]) - 10.0) < 0.3
    pred_chunk = models[0].predict(x_nan, chunk_rows=128)
    assert pred_chunk.shape == (1200,) and np.all(np.isfinite(pred_chunk))

    # 4. NaN/Inf 必须被 assert_zero_security_codes 拦截
    with pytest.raises(ValueError):
        assert_zero_security_codes({"bad": float("nan")})

    # 5. Zero-copy row_idx path matches pre-sliced fit_predict_segments_fold bit-for-bit
    from research.t0_modular.m2_pure_prediction import RightCensoredKMPrior, fit_predict_segments_fold

    rng_z = np.random.default_rng(123)
    x_all = rng_z.normal(size=(400, 6)).astype(np.float32)
    x_all[5:25, 2] = np.nan
    y_all = rng_z.normal(scale=12.0, size=(400, 4)).astype(np.float64)
    sig_all = rng_z.uniform(10.0, 40.0, size=400)
    days_all = np.repeat(np.arange(20, dtype=np.int64), 20)
    slots_all = np.tile(np.arange(4, dtype=np.int64), 100)
    tr_i = np.arange(0, 240, dtype=np.int64)
    va_i = np.arange(240, 340, dtype=np.int64)
    te_i = np.arange(340, 400, dtype=np.int64)
    km_stub = RightCensoredKMPrior(
        prior_by_board_bp={"沪主板": 100.0, "深主板": 100.0, "创业板": 200.0, "科创板": 200.0},
        global_prior_bp=120.0,
        n_observed_by_board={"沪主板": 5, "深主板": 5, "创业板": 5, "科创板": 5},
        n_censored_by_board={"沪主板": 1, "深主板": 1, "创业板": 1, "科创板": 1},
    )
    b_lbls = ["创业板"] * len(te_i)
    pkt_sliced = fit_predict_segments_fold(
        model_slot="test_zc",
        x_train=x_all[tr_i], y_seg_train_bp=y_all[tr_i], sigma_train_bp=sig_all[tr_i],
        x_val=x_all[va_i], y_seg_val_bp=y_all[va_i], sigma_val_bp=sig_all[va_i], day_val=days_all[va_i],
        x_test=x_all[te_i], sigma_test_bp=sig_all[te_i], day_test=days_all[te_i],
        km_prior=km_stub, test_board_labels=b_lbls,
        day_train=days_all[tr_i], slot_train=slots_all[tr_i], slot_val=slots_all[va_i],
        alpha_base=10.0,
    )
    pkt_idx = fit_predict_segments_fold(
        model_slot="test_zc",
        x_train=x_all, y_seg_train_bp=y_all[tr_i], sigma_train_bp=sig_all[tr_i],
        x_val=x_all, y_seg_val_bp=y_all[va_i], sigma_val_bp=sig_all[va_i], day_val=days_all[va_i],
        x_test=x_all, sigma_test_bp=sig_all[te_i], day_test=days_all[te_i],
        km_prior=km_stub, test_board_labels=b_lbls,
        day_train=days_all[tr_i], slot_train=slots_all[tr_i], slot_val=slots_all[va_i],
        alpha_base=10.0,
        train_idx=tr_i, val_idx=va_i, test_idx=te_i,
    )
    np.testing.assert_array_equal(pkt_sliced.segment_mean_bp, pkt_idx.segment_mean_bp)
    np.testing.assert_array_equal(pkt_sliced.total_gross_lcb_bp, pkt_idx.total_gross_lcb_bp)
    np.testing.assert_array_equal(pkt_sliced.optimal_horizon_idx, pkt_idx.optimal_horizon_idx)


def test_exit_lock_bit_polarity_and_passive_queue_calibration() -> None:
    """Exit-lock bits follow position exit direction, and flat unchanged quotes do not peg passive p_fill."""
    from research.t0_modular.run_modular_dev_experiments import (
        _calibrate_passive_fold,
        detect_position_exit_locks,
    )
    from research.t0_track_b.panel_v2_schema import exit_next_buy_bit, exit_next_sell_bit

    # Row 0: limit-UP (ask=0, bid=12.0, C++ sets exit_next_buy_bit(1) = cannot BUY)
    #   -> BUY_FIRST exit (sell into BID) is UNLOCKED; SELL_FIRST exit (buy from ASK) is LOCKED.
    # Row 1: limit-DOWN (bid=0, ask=8.0, C++ sets exit_next_sell_bit(1) = cannot SELL)
    #   -> BUY_FIRST exit (sell into BID) is LOCKED; SELL_FIRST exit (buy from ASK) is UNLOCKED.
    # Row 2: bit-only limit-UP check (two-sided quotes finite, only exit_next_buy_bit(1) set)
    # Row 3: bit-only limit-DOWN check (two-sided quotes finite, only exit_next_sell_bit(1) set)
    vb = np.array([True, True, True, True], dtype=bool)
    elf = np.array(
        [
            exit_next_buy_bit(1),
            exit_next_sell_bit(1),
            exit_next_buy_bit(1),
            exit_next_sell_bit(1),
        ],
        dtype=np.uint32,
    )
    has_lim = np.array([True, True, True, True], dtype=bool)
    lu = np.array([12.0, 12.0, 12.0, 12.0], dtype=np.float64)
    ld = np.array([8.0, 8.0, 8.0, 8.0], dtype=np.float64)
    e5_b = np.array([12.0, 0.0, 10.0, 10.0], dtype=np.float64)
    e5_a = np.array([0.0, 8.0, 10.01, 10.01], dtype=np.float64)
    ok_b = np.full(4, 10.0, dtype=np.float64)
    ok_a = np.full(4, 10.01, dtype=np.float64)

    lock_buy_first, lock_sell_first = detect_position_exit_locks(
        valid_book=vb,
        exit_lock_flags=elf,
        has_limits=has_lim,
        ld_px=ld,
        lu_px=lu,
        exit_bids=(e5_b, ok_b, ok_b, ok_b),
        exit_asks=(e5_a, ok_a, ok_a, ok_a),
    )
    assert not bool(lock_buy_first[0, 0]) and bool(lock_sell_first[0, 0])
    assert bool(lock_buy_first[0, 1]) and not bool(lock_sell_first[0, 1])
    assert not bool(lock_buy_first[0, 2]) and bool(lock_sell_first[0, 2])
    assert bool(lock_buy_first[0, 3]) and not bool(lock_sell_first[0, 3])

    # Flat unchanged 1-tick quotes with low turnover vs deep resting book must NOT peg fill_rate_1tick near 0.85-0.90
    n = 300
    cal = _calibrate_passive_fold(
        tr_idx=np.arange(n, dtype=np.int64),
        bid1=np.full(n, 10.00, dtype=np.float32),
        ask1=np.full(n, 10.01, dtype=np.float32),
        en_buy_px=np.full(n, 10.01, dtype=np.float32),
        en_sell_px=np.full(n, 10.00, dtype=np.float32),
        prior_sigma=np.full(n, 20.0, dtype=np.float32),
        t1m_rmb=np.full(n, 100_000.0, dtype=np.float32),
        d10_bid_rmb=np.full(n, 4_000_000.0, dtype=np.float32),
        d10_ask_rmb=np.full(n, 4_000_000.0, dtype=np.float32),
    )
    assert cal.fill_rate_1tick < 0.25


def test_opus_audit_causal_rank_discrete_passive_m3_exit_and_multiday_lock() -> None:
    """Covers Opus P0-2, P0-3, P1-1, P1-2, and P1-5."""
    from research.t0_modular.m2_pure_prediction import compute_cross_sectional_rank_pct
    from research.t0_modular.run_modular_dev_experiments import (
        _CLOSE_1456_EXIT_NS,
        check_passive_fill_3s_vec,
    )

    # 1. Opus P0-2: Mutating 14:35 scores must not change 09:35:05 cs_rank_pct
    t_early = OPENING_ANCHOR_SLOT_V5_NS
    t_late = (14 * 60 + 35) * 60_000_000_000
    d_arr = np.zeros(80, dtype=np.int64)
    t_arr = np.concatenate([np.full(40, t_early, dtype=np.int64), np.full(40, t_late, dtype=np.int64)])
    s_a = np.concatenate([np.linspace(1.0, 40.0, 40), np.linspace(1.0, 40.0, 40)])
    s_b = np.concatenate([np.linspace(1.0, 40.0, 40), np.linspace(1000.0, 2000.0, 40)])
    r_a = compute_cross_sectional_rank_pct(s_a, d_arr, decision_ns=t_arr)
    r_b = compute_cross_sectional_rank_pct(s_b, d_arr, decision_ns=t_arr)
    np.testing.assert_array_equal(r_a[:40], r_b[:40])

    # 2. Opus P0-3: Discrete 3s passive fill rejects LOCF / flat low-vol quotes and fills price-through
    fills = check_passive_fill_3s_vec(
        is_buy_first=np.array([True, True, True], dtype=bool),
        bid1=np.array([10.00, 10.00, 10.00]),
        ask1=np.array([10.01, 10.01, 10.01]),
        en_buy_px=np.array([10.01, 10.01, 9.99]),
        en_sell_px=np.array([10.00, 10.00, 9.98]),
        t1m_rmb=np.array([100_000.0, 10_000_000.0, 100_000.0]),
        d10_bid_rmb=np.array([4_000_000.0, 4_000_000.0, 4_000_000.0]),
        d10_ask_rmb=np.array([4_000_000.0, 4_000_000.0, 4_000_000.0]),
        is_locf_book=np.array([False, True, False], dtype=bool),
    )
    assert fills.tolist() == [False, False, True]

    # 3. Opus P1-1: M3 exit_cost_bp matches 0.5 * spread_bp + median_exit_sweep_bp
    phi_tbl = _make_synthetic_phi_table()
    pcal = PassiveExecutionCalibration(exit_passive_cost_bp_floor=0.0, median_exit_sweep_bp=2.5)
    dec = select_microstructure_execution(
        side=Side.BUY_FIRST, board_code="300", mid_px=10.0, bid1_px=9.99, ask1_px=10.01,
        seg_lcb_bp=(20.0, 10.0, 10.0, 10.0), hazard_prob=0.0, expected_tail_loss_bp=0.0,
        prior_sigma_bp=25.0, phi_table=phi_tbl, passive_cal=pcal, force_active_sweep=True,
    )
    assert dec.exit_cost_bp == pytest.approx(0.5 * 20.0 + 2.5, abs=1e-9)

    # 4. Opus P1-2 & P1-5: 14:56 close exit clock and multi-day locked leg freezes cash & inventory until unseal_date
    assert _CLOSE_1456_EXIT_NS == (14 * 60 + 56) * 60_000_000_000
    w_all = {10: 1.0}
    o_lock = LedgerIntentOrder(
        order_id=1, date="2024-05-14", decision_ns=OPENING_ANCHOR_SLOT_V5_NS, code_idx=10,
        board_label="创业板", side=Side.BUY_FIRST, notional_rmb=10_000_000.0, mid_px=20.0,
        limit_up_px=24.0, limit_down_px=16.0, expected_net_edge_bp=30.0, realized_mid_gross_bp=-100.0,
        entry_slip_bp=2.0, exit_slip_bp=2.0, exit_ns=_CLOSE_1456_EXIT_NS,
        is_exit_locked=True, f5_tail_loss_bp=50.0, unseal_date="2024-05-16",
    )
    # Day 2 has 10M free cash budget, ALL frozen by o_lock until 2024-05-16 -> new BUY_FIRST must be rejected
    o_d2 = LedgerIntentOrder(
        order_id=2, date="2024-05-15", decision_ns=OPENING_ANCHOR_SLOT_V5_NS, code_idx=10,
        board_label="创业板", side=Side.BUY_FIRST, notional_rmb=1_000_000.0, mid_px=20.0,
        limit_up_px=24.0, limit_down_px=16.0, expected_net_edge_bp=30.0, realized_mid_gross_bp=20.0,
        entry_slip_bp=2.0, exit_slip_bp=2.0, exit_ns=_CLOSE_1456_EXIT_NS,
    )
    # Day 3 unseals -> cash returns, order fills
    o_d3 = LedgerIntentOrder(
        order_id=3, date="2024-05-16", decision_ns=OPENING_ANCHOR_SLOT_V5_NS, code_idx=10,
        board_label="创业板", side=Side.BUY_FIRST, notional_rmb=1_000_000.0, mid_px=20.0,
        limit_up_px=24.0, limit_down_px=16.0, expected_net_edge_bp=30.0, realized_mid_gross_bp=20.0,
        entry_slip_bp=2.0, exit_slip_bp=2.0, exit_ns=_CLOSE_1456_EXIT_NS,
    )
    res_lock = run_unified_t1_ledger(
        orders=[o_lock, o_d2, o_d3],
        dates=["2024-05-14", "2024-05-15", "2024-05-16"],
        base_weights=w_all,
        config=make_standard_portfolio_config(ALL_MKT_90_SPOT_10_CASH, f_fut=0.0),
    )
    assert [t.order_id for t in res_lock.settled_trades] == [1, 3]
    assert res_lock.cash_reject_count == 1
    assert res_lock.max_conservation_err_rmb < 1e-6

