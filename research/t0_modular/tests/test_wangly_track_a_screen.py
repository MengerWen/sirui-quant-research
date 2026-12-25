"""研发线 A（wangly 独立全开发期）单测与因果/守恒/脱敏证伪套件。"""
from __future__ import annotations

import numpy as np
import pytest

from research.t0_eval_fixture.dev_catalog import (
    CatalogBoundaryError,
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes as assert_zero_codes_strict,
)
from research.t0_modular.contracts import (
    SecurityCodeLeakError,
    assert_zero_security_codes as assert_zero_codes_contracts,
)
from research.t0_modular.m1_panel_clock import (
    STATE_CALM_VALID_ZERO,
    STATE_MISSING_OR_HALTED,
    separate_calm_zero_from_missing,
)
from research.t0_modular.track_a_factor_factory import (
    build_f27_and_mechanism_splits,
    decompose_trait_and_surprise,
    evaluate_coverage_curve_full,
    extract_full683_causal_features,
    unbind_dual_side_window_states,
)


def _full683_cutoffs() -> tuple[str, ...]:
    items = [f"{m // 60:02d}:{m % 60:02d}" for m in range(570, 601)]
    items += [f"{m // 60:02d}:{m % 60:02d}" for m in range(605, 691, 5)]
    items += [f"{m // 60:02d}:{m % 60:02d}" for m in range(780, 881, 5)]
    items += [f"{m // 60:02d}:{m % 60:02d}" for m in range(881, 898)]
    items += ["15:00"]
    assert len(items) == 88
    return tuple(items)


def test_unbind_dual_side_window_states_float32_and_conflict() -> None:
    """验证 float32 精度下双侧共享状态反解、大分子选择与跨侧冲突 fail-closed。"""
    f54_b = np.array([0.10, 0.40, 0.00, 0.25, np.nan], dtype=np.float32)
    f54_s = np.array([0.30, 0.05, 0.20, 0.25, np.nan], dtype=np.float32)
    z_true = np.array([0.65, 0.20, 0.50, 0.40, 0.10], dtype=np.float32)
    p91_b = f54_b * z_true
    p91_s = f54_s * z_true
    # 第 3 行人为注入双侧矛盾，必须 fail-closed 置 NaN 并计入 conflict
    p91_s[3] = np.float32(f54_s[3] * 0.90)
    # 模拟 float32 ULP 误差
    p91_b[0] = np.float32(p91_b[0] + 1e-7)

    res = unbind_dual_side_window_states(
        f54_b, f54_s, {"f91": (p91_b, p91_s)}, eps=1e-6, rtol=1e-3, atol=1e-4
    )
    assert res.names == ("unbound__z_f91", "unbound__z_f91_present")
    z_out = res.features[:, 0]
    p_out = res.features[:, 1]
    assert z_out[0] == pytest.approx(0.65, abs=1e-4) and p_out[0] == 1.0
    assert z_out[1] == pytest.approx(0.20, abs=1e-4) and p_out[1] == 1.0
    assert z_out[2] == pytest.approx(0.50, abs=1e-4) and p_out[2] == 1.0  # 单侧有效恢复
    assert np.isnan(z_out[3]) and p_out[3] == 0.0  # 双侧冲突拒绝
    assert np.isnan(z_out[4]) and p_out[4] == 0.0  # 双缺失
    st = res.audit["per_state"]["f91"]
    assert st["double_support"] == 2
    assert st["single_support"] == 1
    assert st["conflict"] == 1
    assert st["unidentified"] == 1


def test_f27_mechanism_split_and_family_hierarchy() -> None:
    """验证 F27 碰撞时可通过状态响应与完成度拆分区分，以及 4*F55-F54-F56-F57 恒等式。"""
    n = 40
    rng = np.random.default_rng(11)
    names = [
        "old__f26_aggburst_c__score_v2__side_buy__den_all_orders__win_0930_0935",
        "old__f26_aggburst_c__score_v2__side_sell__den_all_orders__win_0930_0935",
        "old__f27_childseq_c__score_v2__side_buy__den_all_orders__win_0930_0935",
        "old__f27_childseq_c__score_v2__side_sell__den_all_orders__win_0930_0935",
        "old__f37_complete_c__side_buy__den_all_orders__win_0930_0935",
        "old__f41_reactive_c__side_buy__den_all_orders__win_0930_0935",
        "old__f54_algo_union_strength__side_buy__den_all_orders__win_0930_0935",
        "old__f55_algo_family_breadth__side_buy__den_all_orders__win_0930_0935",
        "old__f56_algo_second_strongest_family__side_buy__den_all_orders__win_0930_0935",
        "old__f57_algo_third_strongest_family__side_buy__den_all_orders__win_0930_0935",
        "old__f54_algo_union_strength__side_sell__den_all_orders__win_0930_0935",
    ]
    x = rng.uniform(0.1, 0.8, size=(n, len(names))).astype(np.float32)
    # 前两行构造完全相同的原始 F27_buy，但分别由状态响应(高f41/低f37)与完成度(低f41/高f37)主导
    x[0, 2] = 0.4595
    x[1, 2] = 0.4595
    x[0, 5] = 0.99  # 高状态响应
    x[0, 4] = 0.01  # 低完成度
    x[1, 5] = 0.01  # 低状态响应
    x[1, 4] = 0.99  # 高完成度
    # 家族恒等式：假设四家族为 [0.8, 0.6, 0.4, 0.2] -> F55=0.5 -> weakest=0.2
    x[0, 6], x[0, 7], x[0, 8], x[0, 9] = 0.8, 0.5, 0.6, 0.4

    res = build_f27_and_mechanism_splits(x, names, day_idx=np.zeros(n, dtype=np.int64))
    idx_map = {nm: i for i, nm in enumerate(res.names)}
    assert res.features[0, idx_map["f27_state_driven_buy"]] > res.features[1, idx_map["f27_state_driven_buy"]]
    assert res.features[1, idx_map["f27_completion_driven_buy"]] > res.features[0, idx_map["f27_completion_driven_buy"]]
    assert res.features[0, idx_map["weakest_family_buy"]] == pytest.approx(0.2, abs=1e-6)


def test_calm_valid_zero_vs_halted_missing() -> None:
    """验证平静有效零事件与停牌缺数严格分离。"""
    x_raw = np.array([[np.nan, 0.2], [np.nan, np.nan], [0.5, np.nan]], dtype=np.float32)
    is_halted = np.array([False, True, False])
    has_feed = np.array([True, False, True])
    xc, mask = separate_calm_zero_from_missing(x_raw, is_halted, has_feed, sparse_event_col_indices=[0])
    assert xc[0, 0] == 0.0 and mask[0, 0] == STATE_CALM_VALID_ZERO
    assert np.isnan(xc[1, 0]) and mask[1, 0] == STATE_MISSING_OR_HALTED
    assert xc[2, 0] == pytest.approx(0.5)
    assert np.isnan(xc[2, 1]) and mask[2, 1] == STATE_MISSING_OR_HALTED


def test_causal_truncation_trait_surprise_and_full683() -> None:
    """验证 20 日股性/惊奇度与 full683 当日 >=09:36 未来截断零泄漏。"""
    # 1. Trait/Surprise 因果不变性
    v1 = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0])
    v2 = v1.copy()
    v2[5] = 999.0  # 仅修改第 5 日自身值 -> 第 5 日 Trait 不得变，第 6/7 日变化
    v2[6] = -999.0
    d = np.arange(8)
    c = np.zeros(8, dtype=np.int64)
    s = np.zeros(8, dtype=np.int64)
    tr1, su1 = decompose_trait_and_surprise(v1, d, c, s, lookback_days=20, min_hist_days=5)
    tr2, _ = decompose_trait_and_surprise(v2, d, c, s, lookback_days=20, min_hist_days=5)
    assert tr1[5] == pytest.approx(tr2[5])
    assert su1[5] == pytest.approx(6.0 - 3.0)

    # 2. full683 因果不变性：修改当日 cutoff >= 6 (09:36..15:00) 对当日全部特征影响严格为 0
    cutoffs = _full683_cutoffs()
    rng = np.random.default_rng(17)
    n_days, n_stocks = 8, 6
    n_rows = n_days * n_stocks
    day_i = np.repeat(np.arange(n_days), n_stocks)
    code_i = np.tile(np.arange(n_stocks), n_days)
    inc = rng.integers(10, 100, size=(n_rows, 88, 4)).astype(np.float64)
    counts_a = np.cumsum(inc, axis=1)
    counts_a[:, 0, :] = 0.0
    counts_b = counts_a.copy()
    last_day = day_i == (n_days - 1)
    counts_b[last_day, 6:, :] *= 10.0  # 严重污染最后一日 09:36..15:00 未来值

    fa = extract_full683_causal_features(counts_a, None, day_i, code_i, cutoffs, lookback_days=20, min_hist_days=3)
    fb = extract_full683_causal_features(counts_b, None, day_i, code_i, cutoffs, lookback_days=20, min_hist_days=3)
    np.testing.assert_allclose(fa.features[last_day], fb.features[last_day], rtol=0.0, atol=0.0, equal_nan=True)

    # 3. 负控：DevSealedCatalog 必须阻断 > 2025-09-30 越界日期
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    with pytest.raises(CatalogBoundaryError):
        cat.read_parquet("dummy/2025-10-08.parquet")


def test_coverage_curve_full_denominator_conservation_and_telescoping() -> None:
    """验证 1%->20% 覆盖率分母守恒、分档净利伸缩求和与缺失分置末。"""
    rng = np.random.default_rng(31)
    n_days, n_stocks = 20, 100
    n = n_days * n_stocks
    d_idx = np.repeat(np.arange(n_days), n_stocks)
    date_strs = [f"2024-07-{(i % 28) + 1:02d}" for i in range(n_days)]
    sc_base = rng.normal(size=n)
    sc_cand = sc_base.copy()
    sc_cand[0:10] = np.nan  # 注入缺失预测分，不得缩小当日合格分母 100！
    g_raw = 25.0 * sc_base + rng.normal(scale=10.0, size=n)
    g_res = g_raw - 2.0
    cost = np.full(n, 10.0)

    r_b, dm_b, a_b = evaluate_coverage_curve_full(sc_base, g_res, g_raw, cost, d_idx, date_strs)
    r_c, _, a_c = evaluate_coverage_curve_full(
        sc_cand, g_res, g_raw, cost, d_idx, date_strs, baseline_daily_net_by_cov=dm_b
    )
    assert a_b["passed"] and a_c["passed"]
    assert a_b["trades_total_by_cov"] == a_c["trades_total_by_cov"]
    assert a_b["trades_total_by_cov"]["1%"] == 20
    assert a_b["trades_total_by_cov"]["20%"] == 400
    assert sum(row["marginal_trades_total"] for row in r_b) == 400
    # 内部未舍入恒等式误差 < 1e-8；JSON 5 位小数舍入后 6 档累加误差上界为 6 * 5e-6 = 3e-5
    assert a_b["max_acct_identity_err_bp"] < 1e-8
    assert a_b["max_band_telescoping_err_bp"] < 1e-8
    assert sum(row["marginal_daily_total_net_bp"] for row in r_b) == pytest.approx(r_b[-1]["daily_total_net_bp"], abs=3.1e-5)
    assert "delta_daily_total_net_bp" in r_c[-1]


def test_dual_zero_security_code_validators() -> None:
    """验证双重零证券代码校验能拦截真实代码与 NaN，放行合法脱敏汇总。"""
    clean_doc = {
        "schema": "t0_modular.wangly_track_a_receipt.v1",
        "max_date_verified": "2025-09-30",
        "daily_total_net_bp": 0.12345,
        "trades_total": 12450,
    }
    assert_zero_codes_contracts(clean_doc)
    assert_zero_codes_strict(clean_doc)

    with pytest.raises(SecurityCodeLeakError):
        assert_zero_codes_contracts({"bad": "ticker 300750"})
    with pytest.raises(ValueError):
        assert_zero_codes_strict({"bad": "ticker 000001"})
    with pytest.raises(ValueError):
        assert_zero_codes_contracts({"bad": float("nan")})


def test_accumulate_orthogonal_factor_sections_timestamp_array_contract() -> None:
    """回归验证正交因子筛选接口传入等长 int64 时戳数组时正常累积与 BH-FDR 汇总。"""
    from research.t0_eval_fixture.factor_factory import (
        accumulate_orthogonal_factor_sections,
        finalize_orthogonal_factor_batch,
    )

    rng = np.random.default_rng(7)
    oof_dates = ["2024-07-01", "2024-07-02", "2024-07-03", "2024-07-04"]
    n_per_day = 30
    n = len(oof_dates) * n_per_day
    dates_arr = np.repeat(oof_dates, n_per_day)
    slots_arr = np.full(n, "open_0935", dtype=object)
    ts_ns = np.full(n, (9 * 3600 + 35 * 60) * 1_000_000_000, dtype=np.int64)
    cand = rng.normal(size=n).astype(np.float32)
    y_m = (5.0 * cand + rng.normal(scale=10.0, size=n)).astype(np.float32)

    acc = accumulate_orthogonal_factor_sections(
        dates=dates_arr,
        slot_keys=slots_arr,
        feature_available_at_ns=ts_ns,
        decision_at_ns=ts_ns,
        candidate_factors={"synth_orth": cand},
        clean_residual_bp_by_horizon={"morning": y_m},
        arrival_half_spread_bp=np.full(n, 4.0, dtype=np.float64),
        prior_liquidity_rmb=np.full(n, 1e6, dtype=np.float64),
        base_factors=rng.normal(size=(n, 2)),
        f5_lock_flags=np.zeros(n, dtype=bool),
        oof_dates=oof_dates,
    )
    rep = finalize_orthogonal_factor_batch([acc], min_coverage_rate=0.05)
    assert rep["n_candidates"] == 1
    assert "synth_orth" in rep["factors"]
    assert 0.0 <= rep["factors"]["synth_orth"]["fdr_q_value_peak"] <= 1.0
