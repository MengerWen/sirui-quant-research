"""波次 3 轨 C（w3-track-c-lgbm-synth）机制、防泄漏、轨 B 标定接入与 D1 分侧拆账单元测试。

全部 Parquet 读取严格经 DevSealedCatalog（零 AST 裸读违约）；
全部日期严守 <= 2024-06-28（阶段 1 零 OOF 标签触碰）。
"""
from __future__ import annotations

import ast
import datetime as dt
import json
import os
from pathlib import Path
import sys
import time
from typing import Any

import research.t0_wave3_synth  # noqa: F401  # win32 下先于 numpy/pyarrow 预加载 lib_lightgbm.dll

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from research.t0_eval_fixture import dev_catalog, wave_spec_schema
from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    CatalogBoundaryError,
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
    scan_ast_raw_parquet_violations,
    scan_source_for_raw_parquet_violations,
)
from research.t0_eval_fixture.eval_kernel import (
    CausalLeakageError,
    assert_causal_invariance,
    eval_kernel_sha256,
)
from research.t0_track_b.dual_market_eval_v2 import (
    EXPECTED_BOOK_SHA256,
    EXPECTED_V2_DEV_CATALOG_SHA256,
    EXPECTED_V2_KERNEL_SHA256,
    EXPECTED_V2_WAVE_SPEC_SHA256,
)
from research.t0_track_b.panel_v2_schema import (
    BASE_SNAPSHOT_V2_COLS,
    CUTOFF_L2_FEATURE_COLS,
    DECISION_CUTOFFS_NS_V2,
    SECOND_NS,
    exit_decision_ns_v2,
)
from research.t0_wave3_synth import (
    BENCHMARK_IC_500,
    BENCHMARK_IF_300,
    BENCHMARK_IM_1000_2000,
    BOOK_JSON_GROUPS_EXPECTED,
    CUSTOM_BASKET_SLICE,
    D1_SIDE_KEYS,
    DEFAULT_3M_SE_FLOOR_BP,
    DEFAULT_LGBM_FEATURE_FRACTION,
    DEFAULT_LGBM_LAMBDA_L2,
    DEFAULT_MAX_INTRA_CORR,
    FUTURES_BAR_LAG_STEP_NS,
    L2_PRE60S_VALID_MASK_COL,
    MANDATORY_UNIVERSE_SLICES,
    PRICE_BUCKET_LABELS,
    REQUIRED_COND_STATE_KEYS,
    SIGNAL_STREAM_V11_COLUMNS,
    TRACK_B_CALIBRATION_SCHEMA,
    UNLOCK_093505_NS,
    WARMUP_CUTOFF_DATE,
    CausalRollingStandardizer,
    ConfirmedWakeupModel,
    FeaturePluginRegistry,
    Grid18Model,
    LegacyV2FlatTakerCostModel,
    MarketDriftHead,
    RidgeBaselineModel,
    SplitRegimeSynthPipeline,
    TrackBConditionalCostAdapter,
    U4NetBetaPairCandidate,
    admit_features_mature_fold,
    assert_minute_bridge_clock_gate,
    assert_phase1_warmup_label_firewall,
    attribute_seven_universe_slices,
    build_default_feature_registry,
    build_signal_stream_v11_table,
    compute_lot_reject_telemetry,
    compute_symmetric_gross_edge_lcb,
    default_unlock_clock_ns,
    estimate_rolling_horizon_beta_h,
    evaluate_conditional_cost,
    export_signal_stream_v11_parquet,
    filter_confirmed_wakeups,
    join_and_gate_panel_features,
    map_slice_to_book_json_group,
    read_signal_stream_v11_parquet,
    resolve_calibration_horizon,
    resolve_matched_benchmark,
    resolve_ticket_bucket_label,
    select_causal_custom_vol_depth_basket,
    select_u4_paired_with_net_beta_drift,
    size_sliced_t0_order,
    validate_signal_stream_v11,
    verify_wave3_frozen_contracts,
)
import scripts.run_t0_wave3_synth as w3_cli

RUNTIME_ROOT = Path(os.environ.get("SIRUI_T0_RUNTIME_ROOT", "E:/MG/_TaskRuntime/sirui/active/t0-fp-20261222"))
REAL_CONTRACTS_PATH = RUNTIME_ROOT / "wave3_specs" / "wave3_four_track_contracts.json"
REAL_BOOK_JSON_PATH = RUNTIME_ROOT / "stage0-wenjie-doris" / "book.json"
REAL_TRACK_B_CAL_JSON_PATH = RUNTIME_ROOT / "wave3-track-b-exec" / "synthetic_warmup_calibration_smoke.json"
REAL_TRACK_B_WARMUP117D_JSON_PATH = RUNTIME_ROOT / "wave3-track-b-exec" / "asymmetric_exec_cost_table_warmup117d.json"


def _require_runtime_paths(*paths: Path) -> None:
    missing = [str(p) for p in paths if not p.is_file()]
    if missing and os.name == "posix":
        pytest.skip(f"POSIX runtime fixture missing (set SIRUI_T0_RUNTIME_ROOT): {missing[0]}")


def _warmup_days(n_days: int, *, end: str = WARMUP_CUTOFF_DATE) -> list[str]:
    cur = dt.date.fromisoformat(end)
    out: list[str] = []
    while len(out) < n_days:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur -= dt.timedelta(days=1)
    out.reverse()
    return out


# =============================================================================
# 1. 冻结四文件 SHA-256、AST 零裸读 Parquet 与 v1.1 契约静态核验
# =============================================================================

def test_01_frozen_sha256_zero_ast_raw_parquet_and_wave3_contract() -> None:
    _require_runtime_paths(REAL_CONTRACTS_PATH, REAL_BOOK_JSON_PATH)
    assert eval_kernel_sha256() == EXPECTED_V2_KERNEL_SHA256
    assert file_sha256(Path(dev_catalog.__file__).resolve()) == EXPECTED_V2_DEV_CATALOG_SHA256
    assert file_sha256(Path(wave_spec_schema.__file__).resolve()) == EXPECTED_V2_WAVE_SPEC_SHA256
    assert file_sha256(REAL_BOOK_JSON_PATH) == EXPECTED_BOOK_SHA256

    w3_dir = Path(__file__).resolve().parent.parent
    cli_path = Path(w3_cli.__file__).resolve()
    assert scan_ast_raw_parquet_violations(w3_dir) == []
    assert scan_source_for_raw_parquet_violations(cli_path.read_text(encoding="utf-8"), rel_path=cli_path.name) == []

    doc, summary = verify_wave3_frozen_contracts(
        REAL_CONTRACTS_PATH, REAL_BOOK_JSON_PATH, extra_ast_scan_paths=(cli_path,),
    )
    assert doc["schema"] == "t0fp.wave3.four_track_contracts.v1.2"
    assert summary["ast_raw_parquet_violations"] == 0
    assert summary["frozen_book_json_sha256"] == EXPECTED_BOOK_SHA256
    assert_zero_security_codes(summary)


# =============================================================================
# 2. P7 预热期标签硬防火墙（严锁 <= 2024-06-28）
# =============================================================================

def test_02_phase1_warmup_label_firewall_blocks_oof_dates() -> None:
    ok_days = _warmup_days(15)
    audit = assert_phase1_warmup_label_firewall(ok_days)
    assert audit["max_label_date"] <= WARMUP_CUTOFF_DATE
    assert audit["oof_label_days_touched"] == 0
    assert len(audit["warmup_dates_sha256"]) == 64

    with pytest.raises(CausalLeakageError):
        assert_phase1_warmup_label_firewall([*ok_days, "2024-07-01"])

    # 流水线默认 phase1_warmup_only=True 必须拦截 OOF 日期
    rng = np.random.default_rng(1)
    pipe = SplitRegimeSynthPipeline(phase1_warmup_only=True)
    with pytest.raises(CausalLeakageError):
        pipe.fit_predict_expanding_folds(
            X=rng.normal(size=(10, 3)),
            y_resid_bp=rng.normal(size=10),
            feature_names=["snap_l10_imb", "snap_spread_bp", "l2_pre60s_parent_order_net_buy_ratio"],
            dates=["2024-06-28"] * 9 + ["2024-07-01"],
            day_idx=np.arange(10),
            maturity_day_idx=np.arange(10),
            trigger_kind=np.zeros(10, dtype=np.uint8),
            confirmed_wakeup_mask=np.zeros(10, dtype=bool),
            fold_first_day_indices=[5],
        )


# =============================================================================
# 3. Grid18Model 与 ConfirmedWakeupModel 物理列隔离 + 无方向裸成交额唤醒废弃
# =============================================================================

def test_03_physical_column_isolation_grid18_vs_confirmed_wakeup() -> None:
    reg = build_default_feature_registry()
    all_cols = list(BASE_SNAPSHOT_V2_COLS[:5]) + list(CUTOFF_L2_FEATURE_COLS) + ["snap_flow_signed_15s", "l2_pre60s_custom_w3"]
    grid_cols = reg.select_columns_for_regime(all_cols, "grid18")
    wake_cols = reg.select_columns_for_regime(all_cols, "confirmed_wakeup")
    assert all(c in grid_cols for c in CUTOFF_L2_FEATURE_COLS)
    assert "l2_pre60s_custom_w3" in grid_cols
    assert not any(c.startswith("l2_pre60s_") for c in wake_cols)

    # 确认唤醒过滤：废弃反号/无方向裸冲击，仅放行同向+有深度
    tk = np.array([0, 1, 1, 1], dtype=np.uint8)
    ok_mask = np.ones(4, dtype=bool)
    sp = np.full(4, 10.0)
    cap = np.full(4, 35.0)
    l10 = np.array([0.0, 0.50, -0.50, 0.50])
    f15 = np.array([0.0, 0.40, -0.40, -0.30])  # row 3 反号必拒
    sb = np.full(4, 0.25)
    ss = np.full(4, 0.25)
    conf, _, _, stats = filter_confirmed_wakeups(
        trigger_kind=tk, base_valid_mask=ok_mask, spread_bp=sp, max_spread_cap=cap,
        snap_l10_imb=l10, snap_flow_signed_15s=f15,
        snap_book_slope_buy=sb, snap_book_slope_sell=ss,
        dist_to_limit_up_bp=np.full(4, 500.0), dist_to_limit_down_bp=np.full(4, 500.0),
        ex_ante_entry_sweep_buy_bp=np.full(4, 2.0), ex_ante_entry_sweep_sell_bp=np.full(4, 2.0),
        prior_liq_rmb=np.full(4, 100_000.0), min_prior_liq_rmb=40_000.0,
    )
    assert conf.tolist() == [False, True, True, False]
    assert stats["dropped_unconfirmed_wakeup_count"] == 1

    # ConfirmedWakeupModel 显式传入 l2_pre60s_* 必须报错；正常训练后 Booster 列完全不含 L2
    rng = np.random.default_rng(7)
    n = 160
    X = rng.normal(size=(n, 4))
    X[:, 2] = 999.0  # 即使塞入极值 L2 列，ConfirmedWakeup 也不得接触
    y = 8.0 * X[:, 0] + rng.normal(0.0, 1.0, size=n)
    fnames = ["snap_l10_imb", "snap_flow_signed_15s", "l2_pre60s_parent_order_net_buy_ratio", "l2_pre60s_active_sweep_minus_passive_asym"]
    d_idx = np.repeat(np.arange(16), 10)
    wake_m = ConfirmedWakeupModel(registry=reg, purge_days=1, num_boost_round=25)
    with pytest.raises(ValueError):
        wake_m.fit(
            X, y, fnames,
            trigger_kind=np.ones(n, dtype=np.uint8),
            day_idx=d_idx, maturity_day_idx=d_idx, first_day_k=20,
            force_features=["snap_l10_imb", "l2_pre60s_parent_order_net_buy_ratio"],
        )
    st_w = wake_m.fit(
        X, y, fnames,
        trigger_kind=np.ones(n, dtype=np.uint8),
        day_idx=d_idx, maturity_day_idx=d_idx, first_day_k=20,
    )
    assert not any(c.startswith("l2_pre60s_") for c in st_w.admitted_cols)
    assert st_w.fold_audit["dropped_cutoff_l2_count"] == 2

    # 篡改测试集中 L2 列数值，ConfirmedWakeup 预测逐位不变（误差 == 0.0）
    X_te1 = rng.normal(size=(20, 4))
    X_te2 = X_te1.copy()
    X_te2[:, 2:] = -1e7
    p1, l1 = wake_m.predict(X_te1, fnames, trigger_kind=np.ones(20, dtype=np.uint8))
    p2, l2 = wake_m.predict(X_te2, fnames, trigger_kind=np.ones(20, dtype=np.uint8))
    assert np.array_equal(p1, p2) and np.array_equal(l1, l2)

    # Grid18Model 拒绝唤醒行，ConfirmedWakeupModel 拒绝网格行
    grid_m = Grid18Model(registry=reg, purge_days=1, num_boost_round=20)
    with pytest.raises(ValueError):
        grid_m.fit(X, y, fnames, trigger_kind=np.ones(n, dtype=np.uint8), day_idx=d_idx, maturity_day_idx=d_idx, first_day_k=20)
    with pytest.raises(ValueError):
        wake_m.fit(X, y, fnames, trigger_kind=np.zeros(n, dtype=np.uint8), day_idx=d_idx, maturity_day_idx=d_idx, first_day_k=20)


# =============================================================================
# 4. 异步唤醒零同桶/当日截面标准化泄漏测试
# =============================================================================

def test_04_async_wakeup_standardization_zero_same_bucket_or_sameday_leakage() -> None:
    rng = np.random.default_rng(13)
    X_tr = rng.normal(loc=2.0, scale=3.0, size=(200, 3))
    d_tr = np.repeat(np.arange(10), 20)
    std = CausalRollingStandardizer().fit(
        X_tr, ["f1", "f2", "f3"],
        day_idx=d_tr, maturity_day_idx=d_tr, first_day_k=12, purge_days=1,
    )
    # 篡改训练边界违约必抛 CausalLeakageError
    with pytest.raises(CausalLeakageError):
        CausalRollingStandardizer().fit(
            X_tr, ["f1", "f2", "f3"],
            day_idx=d_tr, maturity_day_idx=np.full(200, 11), first_day_k=12, purge_days=1,
        )

    # 同一天异步唤醒批次：极端污染同桶/当日其他行后，目标行 row 0 标准化结果逐位不变
    X_wake_a = np.array([
        [2.5, -1.0, 4.0],
        [3.0, 0.5, 1.0],
        [1.5, 2.0, 0.5],
        [4.0, -3.0, 2.0],
    ])
    X_wake_b = X_wake_a.copy()
    X_wake_b[1:] = 1e6
    z_a = std.transform(X_wake_a, ["f1", "f2", "f3"])
    z_b = std.transform(X_wake_b, ["f1", "f2", "f3"])
    assert z_a[0].tobytes() == z_b[0].tobytes()
    # 单行独立调用与批量调用亦逐位相等
    z_single = std.transform(X_wake_a[:1], ["f1", "f2", "f3"])
    assert z_a[0].tobytes() == z_single[0].tobytes()


# =============================================================================
# 5. 成熟历史 purge、|corr|<0.70 族内去重与物理列切片零孤立树
# =============================================================================

def test_05_mature_history_purge_and_within_family_corr_dedup_and_column_slicing() -> None:
    rng = np.random.default_rng(21)
    n_days = 20
    rows_per_day = 25
    n = n_days * rows_per_day
    d_idx = np.repeat(np.arange(n_days), rows_per_day)
    m_idx = d_idx.copy()

    # 同族高相关两列 (corr > 0.99) + 1 个纯噪声列 + 1 个正交信号列
    s1 = rng.normal(size=n)
    s1_dup = s1 + rng.normal(0.0, 0.05, size=n)
    s2 = rng.normal(size=n)
    noise = rng.normal(size=n)
    X = np.column_stack([s1, s1_dup, s2, noise])
    y = 10.0 * s1 + 8.0 * s2 + rng.normal(0.0, 1.0, size=n)
    fnames = ["snap_l10_imb", "snap_l5_imb", "snap_flow_signed_15s", "ret_15m_bp"]
    reg = build_default_feature_registry()

    # 未成熟样本越过 first_day_k - purge 必拦截
    m_bad = m_idx.copy()
    m_bad[-1] = 19
    with pytest.raises(CausalLeakageError):
        admit_features_mature_fold(
            X=X, y=y, feature_names=fnames, day_idx=d_idx, maturity_day_idx=m_bad,
            first_day_k=20, registry=reg, purge_days=1,
        )

    adm_idx, adm_names, audit = admit_features_mature_fold(
        X=X, y=y, feature_names=fnames, day_idx=d_idx, maturity_day_idx=m_idx,
        first_day_k=21, registry=reg, purge_days=1, max_family_corr=0.70,
    )
    assert audit["max_within_family_abs_corr"] < 0.70
    assert audit["dedup_dropped_count"] >= 1
    # 同族 snap_l10_imb 与 snap_l5_imb 至多保留其一
    assert not (("snap_l10_imb" in adm_names) and ("snap_l5_imb" in adm_names))
    assert "snap_flow_signed_15s" in adm_names

    # LightGBM 物理列切片断言：booster.num_feature() == len(admitted_cols)
    model = Grid18Model(registry=reg, purge_days=1, num_boost_round=40)
    st = model.fit(
        X, y, fnames,
        trigger_kind=np.zeros(n, dtype=np.uint8),
        day_idx=d_idx, maturity_day_idx=m_idx, first_day_k=21,
    )
    assert st.booster.num_feature() == len(st.admitted_cols)
    assert st.fold_audit["booster_num_feature"] == len(st.admitted_cols)
    assert len(st.admitted_cols) < len(fnames)


# =============================================================================
# 6. 非线性交互信号：LightGBM 严格显著优于线性 Ridge 基线
# =============================================================================

def test_06_nonlinear_interaction_lgbm_outperforms_ridge() -> None:
    rng = np.random.default_rng(2026)
    n_days = 32
    rows_per_day = 40
    n = n_days * rows_per_day
    d_idx = np.repeat(np.arange(n_days), rows_per_day)
    x1 = rng.normal(size=n)
    x2 = rng.normal(size=n)
    x3 = rng.normal(size=n)
    # 纯非线性交互信号（对 x1, x2 的边际线性相关均为 ~0）
    y = 20.0 * np.sign(x1) * np.sign(x2) * (np.abs(x1) * np.abs(x2) > 0.2).astype(float) + rng.normal(0.0, 2.0, size=n)
    X = np.column_stack([x1, x2, x3])
    fnames = ["snap_l10_imb", "snap_flow_signed_15s", "ret_1m_bp"]

    tr = d_idx < 23
    te = d_idx >= 24
    ridge = RidgeBaselineModel(alpha=1.0, purge_days=1).fit(
        X[tr], y[tr], fnames, day_idx=d_idx[tr], maturity_day_idx=d_idx[tr], first_day_k=24,
    )
    p_ridge = ridge.predict(X[te], fnames)

    lgbm_m = Grid18Model(
        purge_days=1, num_boost_round=120, num_leaves=15, max_depth=4, learning_rate=0.06,
    )
    st = lgbm_m.fit(
        X[tr], y[tr], fnames,
        trigger_kind=np.zeros(int(np.sum(tr)), dtype=np.uint8),
        day_idx=d_idx[tr], maturity_day_idx=d_idx[tr], first_day_k=24,
    )
    p_lgbm, p_lgbm_lcb = lgbm_m.predict(
        X[te], fnames, trigger_kind=np.zeros(int(np.sum(te)), dtype=np.uint8),
    )

    mse_ridge = float(np.mean((y[te] - p_ridge) ** 2))
    mse_lgbm = float(np.mean((y[te] - p_lgbm) ** 2))
    assert "snap_l10_imb" in st.admitted_cols and "snap_flow_signed_15s" in st.admitted_cols
    assert mse_lgbm < mse_ridge * 0.45, f"LightGBM MSE {mse_lgbm:.2f} 未显著优于 Ridge {mse_ridge:.2f}"
    assert np.all(p_lgbm_lcb <= p_lgbm + 1e-12)


# =============================================================================
# 7. P2 同期限 beta_h：基准映射、滚动 [T-20, T-1] 因果估计与轨 A 覆盖
# =============================================================================

def test_07_horizon_matched_beta_h_causal_rolling_and_track_a_override() -> None:
    assert resolve_matched_benchmark("CSI300") == BENCHMARK_IF_300
    assert resolve_matched_benchmark("CSI500") == BENCHMARK_IC_500
    assert resolve_matched_benchmark("CSI1000") == BENCHMARK_IM_1000_2000
    assert resolve_matched_benchmark("CSI2000") == BENCHMARK_IM_1000_2000
    assert resolve_matched_benchmark("NON_INDEX_LIQUID") == BENCHMARK_IM_1000_2000

    rng = np.random.default_rng(31)
    n_days = 25
    n_codes = 2
    d_idx = np.repeat(np.arange(n_days), n_codes)
    c_idx = np.tile(np.arange(n_codes), n_days)
    true_b = np.array([0.6, 1.8])
    rb = rng.normal(0.0, 20.0, size=n_days)
    bench_r = np.repeat(rb, n_codes)
    stock_r = true_b[c_idx] * bench_r + rng.normal(0.0, 2.0, size=len(d_idx))

    # 污染最后一天 T=24 的收益，验证当日估计 beta_h 不受 T 日污染（严格 <= T-1）
    stock_r_poll = stock_r.copy()
    stock_r_poll[d_idx == 24] = -99999.0
    bh_a, used_a = estimate_rolling_horizon_beta_h(
        day_idx=d_idx, maturity_day_idx=d_idx, code_id=c_idx,
        stock_ret_h_bp=stock_r, bench_ret_h_bp=bench_r,
        n_days=n_days, n_codes=n_codes, lookback_days=20, shrinkage_obs=2.0,
    )
    bh_b, _ = estimate_rolling_horizon_beta_h(
        day_idx=d_idx, maturity_day_idx=d_idx, code_id=c_idx,
        stock_ret_h_bp=stock_r_poll, bench_ret_h_bp=bench_r,
        n_days=n_days, n_codes=n_codes, lookback_days=20, shrinkage_obs=2.0,
    )
    assert np.all(used_a == False)
    assert np.array_equal(bh_a[d_idx == 24], bh_b[d_idx == 24])
    assert abs(bh_a[(d_idx == 24) & (c_idx == 0)][0] - 0.6) < 0.25
    assert abs(bh_a[(d_idx == 24) & (c_idx == 1)][0] - 1.8) < 0.25

    # 提供轨 A 导出列时优先采用轨 A 值
    ta_col = np.full(len(d_idx), np.nan)
    ta_col[-1] = 2.25
    bh_ta, used_ta = estimate_rolling_horizon_beta_h(
        day_idx=d_idx, maturity_day_idx=d_idx, code_id=c_idx,
        stock_ret_h_bp=stock_r, bench_ret_h_bp=bench_r,
        n_days=n_days, n_codes=n_codes, track_a_beta_h=ta_col,
    )
    assert bool(used_ta[-1]) is True and abs(bh_ta[-1] - 2.25) < 1e-12


# =============================================================================
# 8. 大盘/ETF(+5s) 漂移头因果时戳与 1-tick 投毒检查
# =============================================================================

def test_08_market_drift_head_plus5s_causality_and_1tick_poison_check() -> None:
    rng = np.random.default_rng(41)
    n = 120
    d_idx = np.repeat(np.arange(12), 10)
    mkt_X = rng.normal(size=(n, 2))
    mkt_y = 6.0 * mkt_X[:, 0] + rng.normal(0.0, 2.0, size=n)
    bm = np.array([BENCHMARK_IF_300] * n, dtype=object)
    dec = np.full(n, DECISION_CUTOFFS_NS_V2[1], dtype=np.int64)
    av_ok = dec - SECOND_NS
    av_bad = dec.copy()
    av_bad[0] = dec[0] + 1  # 晚于决策时点 1ns 必须拦截

    head = MarketDriftHead(purge_days=1)
    with pytest.raises(CausalLeakageError):
        head.fit(
            mkt_X=mkt_X, mkt_ret_h_bp=mkt_y, benchmark_id=bm,
            day_idx=d_idx, maturity_day_idx=d_idx, first_day_k=15,
            mkt_feat_avail_ns=av_bad, decision_at_ns=dec,
        )
    head.fit(
        mkt_X=mkt_X, mkt_ret_h_bp=mkt_y, benchmark_id=bm,
        day_idx=d_idx, maturity_day_idx=d_idx, first_day_k=15,
        mkt_feat_avail_ns=av_ok, decision_at_ns=dec,
    )
    pred = head.predict(
        mkt_X=mkt_X[:5], benchmark_id=bm[:5], mkt_feat_avail_ns=av_ok[:5], decision_at_ns=dec[:5],
    )
    assert np.all(pred.mkt_drift_lcb_bp <= pred.mkt_drift_bp)
    assert np.all(pred.mkt_drift_bp <= pred.mkt_drift_ucb_bp)

    # 通过冻结 assert_causal_invariance 检验（含内置 1-tick 未来投毒负控）
    ts_stream = np.array([DECISION_CUTOFFS_NS_V2[1] - 5 * SECOND_NS, DECISION_CUTOFFS_NS_V2[1], DECISION_CUTOFFS_NS_V2[1] + 5 * SECOND_NS], dtype=np.int64)
    m_data = {"available_at_ns": ts_stream, "f0": np.array([1.2, 0.4, 9.9]), "f1": np.array([-0.5, 0.1, -9.9])}

    def _causal_pred(data: dict[str, np.ndarray], cut_ns: int) -> np.ndarray:
        mask = data["available_at_ns"] <= cut_ns
        last_i = int(np.flatnonzero(mask)[-1])
        x_row = np.array([[data["f0"][last_i], data["f1"][last_i]]])
        out = head.predict(
            mkt_X=x_row, benchmark_id=[BENCHMARK_IF_300],
            mkt_feat_avail_ns=np.array([data["available_at_ns"][last_i]]),
            decision_at_ns=np.array([cut_ns]),
        )
        return out.mkt_drift_bp

    proof = assert_causal_invariance(_causal_pred, m_data, int(DECISION_CUTOFFS_NS_V2[1]), value_cols=["f0", "f1"])
    assert proof["passed"] is True and proof["poison_1tick_negative_control_caught"] is True


# =============================================================================
# 9. 双侧带符号对称净 Beta 漂移头：拦截逼空裸卖且中性市场不造成买侧笔数膨胀
# =============================================================================

def test_09_symmetric_two_sided_drift_head_blocks_squeeze_shorts_without_buy_inflation() -> None:
    # (A) 逼空行情：drift=+25bp, lcb=+15bp, ucb=+35bp；同样 residual=+18bp, cost=8bp
    resid = np.array([18.0, 18.0])
    bh = np.array([1.2, 1.2])
    g_squeeze = compute_symmetric_gross_edge_lcb(
        resid_edge_lcb_bp=resid, beta_h=bh,
        mkt_drift_lcb_bp=np.array([15.0, 15.0]),
        mkt_drift_ucb_bp=np.array([35.0, 35.0]),
        side=["buy", "sell"],
    )
    # 卖先腿被重罚至 18 - 1.2*35 = -24bp（强拦截逼空裸卖）
    assert g_squeeze[1] < 0.0 and abs(g_squeeze[1] - (18.0 - 1.2 * 35.0)) < 1e-12
    assert abs(g_squeeze[0] - (18.0 + 1.2 * 15.0)) < 1e-12

    # (B) 急跌行情：drift=-25bp, lcb=-35bp, ucb=-15bp（对称拦截接飞刀裸买）
    g_crash = compute_symmetric_gross_edge_lcb(
        resid_edge_lcb_bp=resid, beta_h=bh,
        mkt_drift_lcb_bp=np.array([-35.0, -35.0]),
        mkt_drift_ucb_bp=np.array([-15.0, -15.0]),
        side=["buy", "sell"],
    )
    assert g_crash[0] < 0.0 and abs(g_crash[0] - (18.0 + 1.2 * (-35.0))) < 1e-12
    assert abs(g_crash[1] - (18.0 - 1.2 * (-15.0))) < 1e-12

    # (C) 中性不确定市场：100 条对称残差信号，lcb=-10bp, ucb=+10bp -> 买/卖入场笔数完全 1:1 零膨胀！
    rng = np.random.default_rng(51)
    r_sym = np.abs(rng.normal(22.0, 8.0, size=100))
    bh_sym = rng.uniform(0.7, 1.5, size=100)
    gb = compute_symmetric_gross_edge_lcb(
        resid_edge_lcb_bp=r_sym, beta_h=bh_sym,
        mkt_drift_lcb_bp=np.full(100, -10.0), mkt_drift_ucb_bp=np.full(100, 10.0),
        side=["buy"] * 100,
    )
    gs = compute_symmetric_gross_edge_lcb(
        resid_edge_lcb_bp=r_sym, beta_h=bh_sym,
        mkt_drift_lcb_bp=np.full(100, -10.0), mkt_drift_ucb_bp=np.full(100, 10.0),
        side=["sell"] * 100,
    )
    assert np.allclose(gb, gs)
    assert int(np.sum(gb > 8.0)) == int(np.sum(gs > 8.0))


# =============================================================================
# 10. U4 同刻配对：仅罚未配平残余净 Beta 名义敞口（绝不重复扣减已对冲敞口）
# =============================================================================

def test_10_u4_pairing_penalizes_only_unpaired_net_beta_residual() -> None:
    t_dec = DECISION_CUTOFFS_NS_V2[1]
    # 场景 1：完全配平（买 100k*1.0 = 100k Beta，卖 100k*1.0 = 100k Beta），即使大盘极端波动也零漂移扣减！
    c_bal = [
        U4NetBetaPairCandidate(
            row_idx=0, date="2024-06-28", decision_at_ns=t_dec, code="000001",
            benchmark_id=BENCHMARK_IM_1000_2000, side="buy", order_rmb=100_000.0, beta_h=1.0,
            resid_edge_lcb_bp=15.0, cost_ucb_bp=10.0,
            mkt_drift_bp=0.0, mkt_drift_lcb_bp=-50.0, mkt_drift_ucb_bp=50.0,
        ),
        U4NetBetaPairCandidate(
            row_idx=1, date="2024-06-28", decision_at_ns=t_dec, code="000002",
            benchmark_id=BENCHMARK_IM_1000_2000, side="sell", order_rmb=100_000.0, beta_h=1.0,
            resid_edge_lcb_bp=15.0, cost_ucb_bp=10.0,
            mkt_drift_bp=0.0, mkt_drift_lcb_bp=-50.0, mkt_drift_ucb_bp=50.0,
        ),
    ]
    sel1, g1, n1, aud1 = select_u4_paired_with_net_beta_drift(c_bal)
    assert sel1 == [0, 1]
    assert aud1["unpaired_net_beta_notional_rmb"] == 0.0
    assert aud1["residual_drift_rmb"] == 0.0
    assert abs(n1[0] - 5.0) < 1e-12 and abs(n1[1] - 5.0) < 1e-12
    assert aud1["conservation_err_rmb"] < 1e-9

    # 场景 2：部分配平（买 120k*1.0=120k Beta，卖 100k*1.0=100k Beta -> 残余净多 +20k Beta）
    c_part = [
        U4NetBetaPairCandidate(
            row_idx=0, date="2024-06-28", decision_at_ns=t_dec, code="000001",
            benchmark_id=BENCHMARK_IM_1000_2000, side="buy", order_rmb=120_000.0, beta_h=1.0,
            resid_edge_lcb_bp=20.0, cost_ucb_bp=10.0,
            mkt_drift_bp=-10.0, mkt_drift_lcb_bp=-30.0, mkt_drift_ucb_bp=10.0,
        ),
        U4NetBetaPairCandidate(
            row_idx=1, date="2024-06-28", decision_at_ns=t_dec, code="000002",
            benchmark_id=BENCHMARK_IM_1000_2000, side="sell", order_rmb=100_000.0, beta_h=1.0,
            resid_edge_lcb_bp=20.0, cost_ucb_bp=10.0,
            mkt_drift_bp=-10.0, mkt_drift_lcb_bp=-30.0, mkt_drift_ucb_bp=10.0,
        ),
    ]
    sel2, g2, n2, aud2 = select_u4_paired_with_net_beta_drift(c_part, beta_imbalance_tol_ratio=0.20)
    assert sel2 == [0, 1]
    assert abs(aud2["matched_hedged_beta_notional_rmb"] - 100_000.0) < 1e-9
    assert abs(aud2["unpaired_net_beta_notional_rmb"] - 20_000.0) < 1e-9
    # 仅残余 20k * (-30bp) = -60 RMB 被扣减，绝不扣减已对冲 100k！
    assert abs(aud2["residual_drift_rmb"] - (-60.0)) < 1e-9
    assert abs(aud2["portfolio_net_lcb_rmb"] - (220.0 - 60.0)) < 1e-9
    assert abs(n2[1] - 10.0) < 1e-12
    assert aud2["conservation_err_rmb"] < 1e-9


# =============================================================================
# 11. P1 联合条件成本接口：直接消费轨 B 联合 ucb，禁止无条件拼装，兼容 book.json 20 组
# =============================================================================

def test_11_p1_cost_model_interface_direct_joint_ucb_no_naive_recombination() -> None:
    _require_runtime_paths(REAL_BOOK_JSON_PATH)
    class _MockTrackBConditionalModel:
        def estimate(self, *, market, board, pool_slice, slot_idx, side, order_rmb, pre_mid, spread_bp, l2_depth_rmb, horizon, cond_state):
            # 刻意让联合成本 ucb 远高于用无条件 p_bar=0.8 与 k_sweep=5 拼装出的朴素值
            if cond_state["pred_drift_bp"] < -15.0:
                return {
                    "entry_cost_bp": 5.0,
                    "exit_expected_cost_bp": 22.0,
                    "exit_cost_lcb_bp": 15.0,
                    "exit_cost_ucb_bp": 32.0,
                    "exit_maker_fill_prob": 0.80,
                    "nofill_adverse_drift_bp": 25.0,
                    "early_fill_opportunity_bp": 1.0,
                    "recommended_exit_mode": "taker_immediate",
                    "total_roundtrip_cost_bp": 33.8,
                    "total_roundtrip_cost_ucb_bp": 43.8,
                    "lot_rejected": False,
                }
            return {
                "entry_cost_bp": 4.0,
                "exit_expected_cost_bp": 3.0,
                "exit_cost_lcb_bp": 1.0,
                "exit_cost_ucb_bp": 5.0,
                "exit_maker_fill_prob": 0.80,
                "nofill_adverse_drift_bp": 1.0,
                "early_fill_opportunity_bp": 0.5,
                "recommended_exit_mode": "maker_then_sweep",
                "total_roundtrip_cost_bp": 13.8,
                "total_roundtrip_cost_ucb_bp": 15.8,
                "lot_rejected": False,
            }

    adapter = TrackBConditionalCostAdapter(_MockTrackBConditionalModel())
    bad_cs = {"pred_drift_bp": -20.0, "queue_ahead_ratio": 0.6, "ofi_60s": -0.5, "spread_ticks": 1.0}
    res_adv = evaluate_conditional_cost(
        adapter, market="XSHE", board="300", pool_slice="CSI2000", slot_idx=1,
        side="buy", order_rmb=30_000.0, pre_mid=25.0, spread_bp=8.0,
        l2_depth_rmb=200_000.0, horizon="5m", cond_state=bad_cs,
        cond_state_avail_ns=100, decision_at_ns=100,
    )
    assert res_adv["cost_est_bp"] == 33.8
    assert res_adv["cost_ucb_bp"] == 43.8
    assert res_adv["exec_mode"] == "taker_immediate"
    assert res_adv["nofill_adverse_drift_bp"] == 25.0

    # 缺少 cond_state 键或时间越界必须报错
    with pytest.raises(ValueError):
        evaluate_conditional_cost(
            adapter, market="XSHE", board="300", pool_slice="CSI2000", slot_idx=1,
            side="buy", order_rmb=30_000.0, pre_mid=25.0, spread_bp=8.0,
            l2_depth_rmb=200_000.0, horizon="5m", cond_state={"pred_drift_bp": 0.0},
        )
    with pytest.raises(CausalLeakageError):
        evaluate_conditional_cost(
            adapter, market="XSHE", board="300", pool_slice="CSI2000", slot_idx=1,
            side="buy", order_rmb=30_000.0, pre_mid=25.0, spread_bp=8.0,
            l2_depth_rmb=200_000.0, horizon="5m", cond_state=bad_cs,
            cond_state_avail_ns=101, decision_at_ns=100,
        )

    # 验证兼容冻结 book.json 20 组与 20k/30k 单调插值
    legacy = LegacyV2FlatTakerCostModel.from_book_json_path(REAL_BOOK_JSON_PATH)
    assert legacy.group_count == BOOK_JSON_GROUPS_EXPECTED
    g_key = map_slice_to_book_json_group("XSHE", "300", "CSI2000")
    assert g_key == "XSHE.chinext.csi2000"
    i20 = legacy.interpolate_one_way_impact_bp(group_key=g_key, side="buy", bin_idx=10, order_rmb=20_000.0, pre_mid=20.0, spread_bp=4.0)
    i30 = legacy.interpolate_one_way_impact_bp(group_key=g_key, side="buy", bin_idx=10, order_rmb=30_000.0, pre_mid=20.0, spread_bp=4.0)
    i50 = legacy.interpolate_one_way_impact_bp(group_key=g_key, side="buy", bin_idx=10, order_rmb=50_000.0, pre_mid=20.0, spread_bp=4.0)
    assert i20 <= i30 <= i50


# =============================================================================
# 12. P6 分档拆单（含 0.25*depth 上限与 10k/20k 下限）与 5 股价桶整手拒单监控
# =============================================================================

def test_12_sliced_ticket_sizing_and_lot_reject_telemetry() -> None:
    # 70 元股，目标 25k：legacy 20k 下限只够 300 股(21k)OK；若目标 20k 仅够 200 股(14k)则 legacy 拒单，sliced_20k_30k(10k)放行！
    sh_leg, n_leg, rej_leg, _ = size_sliced_t0_order(
        board="00", side="buy", ref_price=70.0, target_ticket_rmb=20_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=500_000.0,
        inv_cap_rmb=500_000.0, mode="legacy_100k_parity",
    )
    sh_slc, n_slc, rej_slc, _ = size_sliced_t0_order(
        board="00", side="buy", ref_price=70.0, target_ticket_rmb=20_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=500_000.0,
        inv_cap_rmb=500_000.0, mode="sliced_20k_30k",
    )
    assert rej_leg is True and sh_leg == 0
    assert rej_slc is False and sh_slc == 200 and abs(n_slc - 14_000.0) < 1e-9

    # 盘口深度封顶 0.25 * 60_000 = 15_000 RMB
    sh_dp, n_dp, rej_dp, _ = size_sliced_t0_order(
        board="00", side="buy", ref_price=10.0, target_ticket_rmb=50_000.0,
        prior_20d_3m_turnover_med_rmb=5_000_000.0, pre_opp_l2_depth_rmb=60_000.0,
        inv_cap_rmb=500_000.0, mode="sliced_20k_30k",
    )
    assert rej_dp is False and sh_dp == 1500 and abs(n_dp - 15_000.0) < 1e-9

    tel = compute_lot_reject_telemetry(
        pool_slices=["CSI2000", "CSI2000", "CSI300"],
        ref_prices=[70.0, 75.0, 8.0],
        lot_rejected=[True, False, False],
    )
    assert tel["CSI2000"]["50-100"]["total"] == 2
    assert abs(tel["CSI2000"]["50-100"]["lot_reject_rate"] - 0.5) < 1e-12
    assert tuple(tel["CSI300"].keys()) == PRICE_BUCKET_LABELS
    assert_zero_security_codes(tel)


# =============================================================================
# 13. <= T-1 因果滚动自定义篮子零前视
# =============================================================================

def test_13_causal_custom_vol_depth_basket_zero_lookahead() -> None:
    rng = np.random.default_rng(61)
    vol = rng.uniform(20.0, 60.0, size=(25, 10))
    dep = rng.uniform(50_000.0, 300_000.0, size=(25, 10))
    mask_clean = select_causal_custom_vol_depth_basket(vol, dep, lookback_days=20, top_k=3)
    assert not np.any(mask_clean[0])  # d=0 严禁前视

    # 极端污染 T=24 当日波动率与深度，T=24 选出篮子必须逐位不变！
    vol_poll = vol.copy()
    dep_poll = dep.copy()
    vol_poll[24] = np.linspace(1.0, 1e6, 10)
    dep_poll[24] = np.linspace(1.0, 1e9, 10)
    mask_poll = select_causal_custom_vol_depth_basket(vol_poll, dep_poll, lookback_days=20, top_k=3)
    assert np.array_equal(mask_clean[24], mask_poll[24])
    assert int(np.sum(mask_clean[24])) == 3


# =============================================================================
# 14. 7 大强制底仓切片零遗漏与零预过滤（保留 CSI2000 与 NON_INDEX_LIQUID）
# =============================================================================

def test_14_seven_universe_slices_complete_attribution_and_no_prefilter() -> None:
    pools = ["CSI300", "CSI500", "CSI1000", "CSI2000", "NON_INDEX_LIQUID"]
    net = np.array([10.0, -5.0, 12.0, 18.0, 14.0])
    ord_r = np.array([30_000.0, 30_000.0, 30_000.0, 20_000.0, 20_000.0])
    sides = ["buy", "sell", "buy", "sell", "buy"]
    regimes = ["grid18", "grid18", "confirmed_wakeup", "grid18", "confirmed_wakeup"]
    cb_mask = np.array([False, False, True, True, False])
    attr = attribute_seven_universe_slices(
        pool_slice=pools, net_edge_lcb_bp=net, suggested_order_rmb=ord_r,
        side=sides, regime_source=regimes, custom_basket_mask=cb_mask,
        dates=["2024-06-28"] * 5,
    )
    assert tuple(attr.keys()) == MANDATORY_UNIVERSE_SLICES
    assert attr["CSI2000"]["entered_rows"] == 1
    assert attr["NON_INDEX_LIQUID"]["entered_rows"] == 1
    assert attr["CSI1800"]["candidate_rows"] == 3  # CSI300 + CSI500 + CSI1000
    assert attr["CSI1800"]["entered_rows"] == 2
    assert attr[CUSTOM_BASKET_SLICE]["entered_rows"] == 2
    assert_zero_security_codes(attr)


# =============================================================================
# 15. 契约 v1.1 精确 26 列 standardized_signal_stream Arrow/Parquet 往返校验
# =============================================================================

def test_15_standardized_signal_stream_v11_exact_26_cols_parquet_roundtrip(tmp_path: Path) -> None:
    expected_26 = (
        "date", "decision_at_ns", "info_available_at_ns", "exit_at_ns", "horizon_tag",
        "code", "market", "board", "pool_slice", "regime_source", "side",
        "resid_edge_bp", "resid_edge_lcb_bp", "beta_h", "beta_20d_mkt",
        "mkt_drift_bp", "mkt_drift_lcb_bp", "mkt_drift_ucb_bp",
        "gross_edge_lcb_bp", "exec_mode", "cost_est_bp", "cost_ucb_bp",
        "net_edge_lcb_bp", "prior_20d_3m_turnover_med_rmb",
        "pre_opp_l2_depth_rmb", "suggested_order_rmb",
    )
    assert SIGNAL_STREAM_V11_COLUMNS == expected_26
    assert len(SIGNAL_STREAM_V11_COLUMNS) == 26

    t_dec = int(DECISION_CUTOFFS_NS_V2[1])
    t_ex = int(exit_decision_ns_v2(t_dec, 1))
    data = {
        "date": ["2024-06-28", "2024-06-28"],
        "decision_at_ns": [t_dec, t_dec],
        "info_available_at_ns": [t_dec - SECOND_NS, t_dec - SECOND_NS],
        "exit_at_ns": [t_ex, t_ex],
        "horizon_tag": ["5m", "5m"],
        "code": ["000001", "688001"],
        "market": ["XSHE", "XSHG"],
        "board": ["00", "688"],
        "pool_slice": ["CSI300", "CSI1000"],
        "regime_source": ["grid18", "confirmed_wakeup"],
        "side": ["buy", "sell"],
        "resid_edge_bp": [25.0, 22.0],
        "resid_edge_lcb_bp": [18.0, 16.0],
        "beta_h": [1.05, 1.35],
        "beta_20d_mkt": [1.02, 1.30],
        "mkt_drift_bp": [2.0, -3.0],
        "mkt_drift_lcb_bp": [-4.0, -9.0],
        "mkt_drift_ucb_bp": [8.0, 3.0],
        "gross_edge_lcb_bp": [13.8, 11.95],
        "exec_mode": ["maker_then_sweep", "taker_immediate"],
        "cost_est_bp": [11.0, 12.5],
        "cost_ucb_bp": [13.0, 14.5],
        "net_edge_lcb_bp": [0.8, -2.55],
        "prior_20d_3m_turnover_med_rmb": [3_000_000.0, 1_800_000.0],
        "pre_opp_l2_depth_rmb": [250_000.0, 180_000.0],
        "suggested_order_rmb": [30_000.0, 20_000.0],
    }
    tbl = build_signal_stream_v11_table(data)
    out_p = tmp_path / "standardized_signal_stream.parquet"
    meta = export_signal_stream_v11_parquet(tbl, out_p, max_date=WARMUP_CUTOFF_DATE)
    assert meta["roundtrip_verified"] is True and meta["columns"] == 26 and meta["rows"] == 2

    cat = DevSealedCatalog(max_date=WARMUP_CUTOFF_DATE)
    rt = read_signal_stream_v11_parquet(out_p, catalog=cat)
    assert tuple(rt.column_names) == expected_26
    assert rt.num_rows == 2

    # 越界日期必须拦截
    bad = dict(data)
    bad["date"] = ["2024-06-28", "2024-07-01"]
    bad_tbl = build_signal_stream_v11_table(bad)
    with pytest.raises(CausalLeakageError):
        validate_signal_stream_v11(bad_tbl, max_date=WARMUP_CUTOFF_DATE)

    # 信息晚于决策时点必须拦截
    bad_t = dict(data)
    bad_t["info_available_at_ns"] = [t_dec + 1, t_dec - SECOND_NS]
    with pytest.raises(CausalLeakageError):
        build_signal_stream_v11_table(bad_t)


# =============================================================================
# 16. 动态插件注册表：支持波次 3 轨 A 新特征族并强制 L2 前缀隔离
# =============================================================================

def test_16_dynamic_plugin_registry_wave3_bridge_columns() -> None:
    reg = build_default_feature_registry()
    reg.register_plugin_column(
        "w3_sector_loo_lead_lag_spillover_3m",
        family="w3_spillover",
        regime_scope="both",
        source_tag="wave3_track_a",
    )
    reg.register_plugin_column(
        "l2_pre60s_w3_replenishment_resilience",
        family="w3_resilience",
        regime_scope="both",  # 必须被强制收紧为 grid18_only!
        source_tag="wave3_track_a",
    )
    spec_l2 = reg.get("l2_pre60s_w3_replenishment_resilience")
    assert spec_l2 is not None and spec_l2.is_cutoff_l2 is True and spec_l2.regime_scope == "grid18_only"
    all_c = ["snap_l10_imb", "w3_sector_loo_lead_lag_spillover_3m", "l2_pre60s_w3_replenishment_resilience"]
    assert "w3_sector_loo_lead_lag_spillover_3m" in reg.select_columns_for_regime(all_c, "confirmed_wakeup")
    assert "l2_pre60s_w3_replenishment_resilience" not in reg.select_columns_for_regime(all_c, "confirmed_wakeup")
    assert "l2_pre60s_w3_replenishment_resilience" in reg.select_columns_for_regime(all_c, "grid18")


# =============================================================================
# 17. 端到端合成预热流水线与 CLI 子命令校验
# =============================================================================

def test_17_end_to_end_pipeline_synthetic_warmup_and_cli_subcommands(tmp_path: Path) -> None:
    _require_runtime_paths(REAL_CONTRACTS_PATH, REAL_BOOK_JSON_PATH)
    work_dir = tmp_path / "receipts"
    scratch = tmp_path / "scratch"
    rc_val = w3_cli.main([
        "validate-contracts",
        "--contracts-json", str(REAL_CONTRACTS_PATH),
        "--book-json", str(REAL_BOOK_JSON_PATH),
        "--work-dir", str(work_dir),
    ])
    assert rc_val == 0
    assert (work_dir / "contracts_validation_receipt.json").is_file()
    assert (work_dir / "SHA256SUMS.txt").is_file()

    rc_bench = w3_cli.main([
        "benchmark-warmup-0oof",
        "--contracts-json", str(REAL_CONTRACTS_PATH),
        "--book-json", str(REAL_BOOK_JSON_PATH),
        "--work-dir", str(work_dir),
        "--scratch-dir", str(scratch),
        "--n-days", "40",
        "--n-stocks", "30",
    ])
    assert rc_bench == 0
    doc = json.loads((work_dir / "warmup_0oof_speed_gate_receipt.json").read_text(encoding="utf-8"))
    assert doc["oof_label_days_touched"] == 0
    assert doc["database_queries"] == 0
    assert doc["stream_columns"] == 26
    assert tuple(doc["seven_slices_present"]) == MANDATORY_UNIVERSE_SLICES
    assert doc["book_json_groups_loaded"] == BOOK_JSON_GROUPS_EXPECTED
    assert doc["ridge_vs_lgbm_grid18"]["lgbm_mse"] < doc["ridge_vs_lgbm_grid18"]["ridge_mse"]
    # 断言事件流同时包含整点网格与确认唤醒双体制，且废弃无方向裸冲击
    assert doc["dropped_unconfirmed_wakeup_count"] > 0
    assert any(doc["slice_attribution"][s]["wakeup_entered_rows"] > 0 for s in MANDATORY_UNIVERSE_SLICES)
    assert any(doc["slice_attribution"][s]["grid18_entered_rows"] > 0 for s in MANDATORY_UNIVERSE_SLICES)
    assert_zero_security_codes(doc)


# =============================================================================
# 18. 工程速度门与确定性复现（同种子逐位一致）
# =============================================================================

def test_18_engineering_speed_gate_and_determinism() -> None:
    _require_runtime_paths(REAL_BOOK_JSON_PATH)
    panel = w3_cli.generate_synthetic_warmup_panel(n_days=36, n_stocks=30, seed=20261223)
    t0 = time.monotonic()
    r1 = w3_cli.run_end_to_end_synth_pipeline(panel=panel, book_json_path=REAL_BOOK_JSON_PATH, phase1_warmup_only=True)
    wall = time.monotonic() - t0
    r2 = w3_cli.run_end_to_end_synth_pipeline(panel=panel, book_json_path=REAL_BOOK_JSON_PATH, phase1_warmup_only=True)

    assert wall < 60.0, f"合成 36d x 30 股工程速度门超限: {wall:.2f}s"
    assert r1["stream_rows"] == r2["stream_rows"]
    assert r1["ridge_vs_lgbm_grid18"] == r2["ridge_vs_lgbm_grid18"]
    assert r1["slice_attribution"] == r2["slice_attribution"]
    assert r1["u4_net_beta_audit"] == r2["u4_net_beta_audit"]


# =============================================================================
# 19. 轨 B 标定表 JSON 加载器：精确对齐探针、双侧对称、禁 p/k 拆拼与预热防火墙
# =============================================================================

def test_19_track_b_calibration_json_loader_exact_probes_and_no_pk_recombination(tmp_path: Path) -> None:
    _require_runtime_paths(REAL_BOOK_JSON_PATH, REAL_TRACK_B_CAL_JSON_PATH)
    raw_doc = json.loads(REAL_TRACK_B_CAL_JSON_PATH.read_text(encoding="utf-8"))
    assert raw_doc["schema"] == TRACK_B_CALIBRATION_SCHEMA
    probes = raw_doc["estimate_roundtrip_probes"]

    # 单参数加载（无 book.json）、from_json 别名与挂接 book.json 三种入口均须无缝可用
    adapter_solo = TrackBConditionalCostAdapter.from_calibration_json(REAL_TRACK_B_CAL_JSON_PATH)
    adapter_alias = TrackBConditionalCostAdapter.from_json(REAL_TRACK_B_CAL_JSON_PATH)
    adapter_book = TrackBConditionalCostAdapter.from_calibration_json(
        REAL_TRACK_B_CAL_JSON_PATH, book_json_path=REAL_BOOK_JSON_PATH,
    )
    assert adapter_solo.calibration_meta is not None
    assert adapter_solo.calibration_meta["oof_label_days_touched"] == 0
    assert adapter_book.group_count == BOOK_JSON_GROUPS_EXPECTED

    cs_adv_buy = {"pred_drift_bp": -12.0, "queue_ahead_ratio": 2.4, "ofi_60s": -0.6, "spread_ticks": 2.0}
    cs_neu_buy = {"pred_drift_bp": 0.0, "queue_ahead_ratio": 1.2, "ofi_60s": 0.1, "spread_ticks": 2.0}

    for adp in (adapter_solo, adapter_alias, adapter_book):
        r_adv = adp.estimate(
            market="XSHE", board="300", pool_slice="CSI1000", slot_idx=1,
            side="buy", order_rmb=30_000.0, pre_mid=20.0, spread_bp=10.0,
            l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_adv_buy,
        )
        r_neu = adp.estimate(
            market="XSHE", board="300", pool_slice="CSI1000", slot_idx=1,
            side="buy", order_rmb=30_000.0, pre_mid=20.0, spread_bp=10.0,
            l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu_buy,
        )
        assert r_adv["recommended_exit_mode"] == probes["adverse_buy_exit_mode"] == "taker_immediate"
        assert abs(r_adv["exit_expected_cost_bp"] - float(probes["adverse_buy_exit_cost_bp"])) < 1e-12
        assert r_neu["recommended_exit_mode"] == probes["neutral_buy_exit_mode"] == "maker_then_sweep"
        assert abs(r_neu["exit_expected_cost_bp"] - float(probes["neutral_buy_exit_cost_bp"])) < 1e-12
        assert r_adv["calibration_fallback_level"] == "exact_cell"
        assert r_neu["calibration_fallback_level"] == "exact_cell"
        assert evaluate_conditional_cost(
            adp, market="XSHE", board="300", pool_slice="CSI1000", slot_idx=1,
            side="buy", order_rmb=30_000.0, pre_mid=20.0, spread_bp=10.0,
            l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_adv_buy,
        )["exec_mode"] == "taker_immediate"

    # 双侧对称与板块别名归一（chinext == 300；卖先腿遇上涨 +12bp 属不利漂移 -> taker_immediate）
    r_chi = adapter_solo.estimate(
        market="XSHE", board="chinext", pool_slice="CSI1000", slot_idx=1,
        side="buy", order_rmb=30_000.0, pre_mid=20.0, spread_bp=10.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_adv_buy,
    )
    r_300 = adapter_solo.estimate(
        market="XSHE", board="300", pool_slice="CSI1000", slot_idx=1,
        side="buy", order_rmb=30_000.0, pre_mid=20.0, spread_bp=10.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_adv_buy,
    )
    assert r_chi["total_roundtrip_cost_bp"] == r_300["total_roundtrip_cost_bp"]

    cs_adv_sell = {"pred_drift_bp": 12.0, "queue_ahead_ratio": 2.4, "ofi_60s": 0.6, "spread_ticks": 2.0}
    r_sell_adv = adapter_solo.estimate(
        market="XSHE", board="300", pool_slice="CSI1000", slot_idx=1,
        side="sell", order_rmb=30_000.0, pre_mid=20.0, spread_bp=10.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_adv_sell,
    )
    r_sell_neu = adapter_solo.estimate(
        market="XSHE", board="300", pool_slice="CSI1000", slot_idx=1,
        side="sell", order_rmb=30_000.0, pre_mid=20.0, spread_bp=10.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu_buy,
    )
    assert r_sell_adv["drift_bin"] == "adverse" and r_sell_adv["recommended_exit_mode"] == "taker_immediate"
    assert r_sell_neu["drift_bin"] == "neutral" and r_sell_neu["recommended_exit_mode"] == "maker_then_sweep"

    # 严禁无条件 p/k 拆拼：只篡改 exit_maker_fill_prob（0.99 vs 0.05），联合往返成本必须逐位一致
    doc_hi = json.loads(json.dumps(raw_doc))
    doc_lo = json.loads(json.dumps(raw_doc))
    doc_hi["cells_by_key"]["XSHE.300.buy.neutral"]["exit_maker_fill_prob"] = 0.99
    doc_lo["cells_by_key"]["XSHE.300.buy.neutral"]["exit_maker_fill_prob"] = 0.05
    p_hi = tmp_path / "cal_p_hi.json"
    p_lo = tmp_path / "cal_p_lo.json"
    p_hi.write_text(json.dumps(doc_hi), encoding="utf-8")
    p_lo.write_text(json.dumps(doc_lo), encoding="utf-8")
    r_hi = TrackBConditionalCostAdapter.from_calibration_json(p_hi).estimate(
        market="XSHE", board="300", pool_slice="CSI1000", slot_idx=1,
        side="buy", order_rmb=30_000.0, pre_mid=20.0, spread_bp=10.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu_buy,
    )
    r_lo = TrackBConditionalCostAdapter.from_calibration_json(p_lo).estimate(
        market="XSHE", board="300", pool_slice="CSI1000", slot_idx=1,
        side="buy", order_rmb=30_000.0, pre_mid=20.0, spread_bp=10.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu_buy,
    )
    assert r_hi["total_roundtrip_cost_bp"] == r_lo["total_roundtrip_cost_bp"]
    assert r_hi["total_roundtrip_cost_ucb_bp"] == r_lo["total_roundtrip_cost_ucb_bp"]

    # 预热期防火墙：越界日期或非零 OOF 天数必须抛 CausalLeakageError
    doc_oof_date = json.loads(json.dumps(raw_doc))
    doc_oof_date["max_calibration_date"] = "2024-07-01"
    p_bad_date = tmp_path / "cal_bad_date.json"
    p_bad_date.write_text(json.dumps(doc_oof_date), encoding="utf-8")
    with pytest.raises(CausalLeakageError):
        TrackBConditionalCostAdapter.from_calibration_json(p_bad_date)

    doc_oof_cnt = json.loads(json.dumps(raw_doc))
    doc_oof_cnt["oof_label_days_touched"] = 1
    p_bad_cnt = tmp_path / "cal_bad_cnt.json"
    p_bad_cnt.write_text(json.dumps(doc_oof_cnt), encoding="utf-8")
    with pytest.raises(CausalLeakageError):
        TrackBConditionalCostAdapter.from_calibration_json(p_bad_cnt)


# =============================================================================
# 20. 轨 B 标定表稀疏桶层级收缩回退与端到端流水线无缝接线
# =============================================================================

def test_20_track_b_calibration_hierarchical_shrinkage_fallback_for_sparse_buckets(tmp_path: Path) -> None:
    _require_runtime_paths(REAL_BOOK_JSON_PATH, REAL_TRACK_B_CAL_JSON_PATH)
    raw_doc = json.loads(REAL_TRACK_B_CAL_JSON_PATH.read_text(encoding="utf-8"))
    cs_neu = {"pred_drift_bp": 0.0, "queue_ahead_ratio": 1.2, "ofi_60s": 0.1, "spread_ticks": 2.0}
    cs_adv = {"pred_drift_bp": -12.0, "queue_ahead_ratio": 2.4, "ofi_60s": -0.6, "spread_ticks": 2.0}

    # (A) 细粒度桶缺失（smoke 表无 XSHE.00）：自动回退 fallback_by_side_bin
    adp_real = TrackBConditionalCostAdapter.from_calibration_json(REAL_TRACK_B_CAL_JSON_PATH)
    r_fb = adp_real.estimate(
        market="XSHE", board="00", pool_slice="CSI300", slot_idx=1,
        side="buy", order_rmb=30_000.0, pre_mid=20.0, spread_bp=10.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu,
    )
    assert r_fb["calibration_fallback_level"] == "fallback_by_side_bin"
    assert abs(r_fb["exit_expected_cost_bp"] - float(raw_doc["fallback_by_side_bin"]["buy.neutral"]["maker_expected_cost_bp"])) < 1e-12

    # (B) 稀疏细粒度桶（n_obs=3 < min_bin_obs=10）乐观污染：层级收缩至父桶后自动禁用 maker 且保留 SE 地板
    doc_sp = json.loads(json.dumps(raw_doc))
    parent_adv = doc_sp["fallback_by_side_bin"]["buy.adverse"]
    doc_sp["cells_by_key"]["XSHE.00.buy.adverse"] = {
        "n_obs": 3,
        "n_days": 2,
        "maker_expected_cost_bp": 4.0,
        "maker_cost_se_bp": 0.0,
        "maker_cost_lcb_bp": 4.0,
        "maker_cost_ucb_bp": 4.0,
        "taker_expected_cost_bp": 5.0,
        "taker_cost_se_bp": 0.0,
        "taker_cost_lcb_bp": 5.0,
        "taker_cost_ucb_bp": 5.0,
        "exit_maker_fill_prob": 0.90,
        "nofill_adverse_drift_bp": 0.0,
        "early_fill_opportunity_bp": 0.0,
        "f5_lock_rate": 0.0,
        "recommended_exit_mode": "maker_then_sweep",
    }
    p_sp = tmp_path / "cal_sparse.json"
    p_sp.write_text(json.dumps(doc_sp), encoding="utf-8")
    r_sp = TrackBConditionalCostAdapter.from_calibration_json(p_sp).estimate(
        market="XSHE", board="00", pool_slice="CSI300", slot_idx=1,
        side="buy", order_rmb=30_000.0, pre_mid=20.0, spread_bp=10.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_adv,
    )
    expected_shrunk_maker = 0.3 * 4.0 + 0.7 * float(parent_adv["maker_expected_cost_bp"])
    assert r_sp["calibration_fallback_level"] == "shrunk_cell_to_side_bin"
    assert abs(r_sp["calibration_shrinkage_weight"] - 0.3) < 1e-12
    assert abs(r_sp["maker_exit_expected_cost_bp"] - expected_shrunk_maker) < 1e-12
    assert r_sp["recommended_exit_mode"] == "taker_immediate"
    assert r_sp["exit_cost_ucb_bp"] > r_sp["exit_expected_cost_bp"]
    assert r_sp["exit_cost_lcb_bp"] <= r_sp["exit_expected_cost_bp"] <= r_sp["exit_cost_ucb_bp"]

    # (C) 稀疏 fallback_by_side_bin（n_obs=4 < 10）：向 global_by_bin 收缩
    doc_sp2 = json.loads(json.dumps(raw_doc))
    doc_sp2["fallback_by_side_bin"]["buy.neutral"]["n_obs"] = 4
    p_sp2 = tmp_path / "cal_sparse_l1.json"
    p_sp2.write_text(json.dumps(doc_sp2), encoding="utf-8")
    r_sp2 = TrackBConditionalCostAdapter.from_calibration_json(p_sp2).estimate(
        market="XSHE", board="00", pool_slice="CSI300", slot_idx=1,
        side="buy", order_rmb=30_000.0, pre_mid=20.0, spread_bp=10.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu,
    )
    assert r_sp2["calibration_fallback_level"] == "shrunk_side_bin_to_global"
    assert abs(r_sp2["calibration_shrinkage_weight"] - 0.4) < 1e-12

    # (D) 缺失整个 drift_bin：保守回退 global 最差 taker 桶
    doc_miss = json.loads(json.dumps(raw_doc))
    doc_miss["cells_by_key"].pop("XSHE.300.buy.adverse", None)
    doc_miss["fallback_by_side_bin"].pop("buy.adverse", None)
    doc_miss["global_by_bin"].pop("adverse", None)
    p_miss = tmp_path / "cal_miss_bin.json"
    p_miss.write_text(json.dumps(doc_miss), encoding="utf-8")
    r_miss = TrackBConditionalCostAdapter.from_calibration_json(p_miss).estimate(
        market="XSHE", board="300", pool_slice="CSI300", slot_idx=1,
        side="buy", order_rmb=30_000.0, pre_mid=20.0, spread_bp=10.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_adv,
    )
    worst_taker_bp = max(float(c["taker_cost_ucb_bp"]) for c in doc_miss["global_by_bin"].values())
    assert r_miss["calibration_fallback_level"] == "global_worst_taker"
    assert r_miss["recommended_exit_mode"] == "taker_immediate"
    assert r_miss["exit_cost_ucb_bp"] >= worst_taker_bp - 1e-12

    # (E) 端到端合成流水线挂接轨 B 标定表 JSON，同时覆盖 maker_then_sweep 与 taker_immediate
    panel = w3_cli.generate_synthetic_warmup_panel(n_days=36, n_stocks=30, seed=20261223)
    res = w3_cli.run_end_to_end_synth_pipeline(
        panel=panel,
        book_json_path=REAL_BOOK_JSON_PATH,
        track_b_calibration_json=REAL_TRACK_B_CAL_JSON_PATH,
        phase1_warmup_only=True,
    )
    assert res["cost_model_source"] == "track_b_calibration_json"
    assert res["book_json_groups_loaded"] == BOOK_JSON_GROUPS_EXPECTED
    assert res["stream_columns"] == 26 and res["stream_rows"] > 0
    assert "maker_then_sweep" in res["exec_mode_counts"]
    assert "taker_immediate" in res["exec_mode_counts"]
    assert_zero_security_codes(res)


# =============================================================================
# 21. 波次 2 Opus 终审 D1：7 切片 by_side 分侧、F5 涨停尾损与宽基漂移拆账
# =============================================================================

def test_21_d1_by_side_and_f5_tail_decomposition_in_seven_slice_attribution() -> None:
    pools: list[str] = []
    sides: list[str] = []
    regimes: list[str] = []
    orders: list[float] = []
    gross_bp: list[float] = []
    cost_bp: list[float] = []
    net_bp: list[float] = []
    f5_flags: list[bool] = []
    bm_drift: list[float] = []
    cb_mask: list[bool] = []
    dates: list[str] = []

    def _add(pool: str, side: str, g: float, c: float, is_f5: bool, dr: float, in_cb: bool = False) -> None:
        pools.append(pool)
        sides.append(side)
        regimes.append("grid18")
        orders.append(100_000.0)
        gross_bp.append(g)
        cost_bp.append(c)
        net_bp.append(g - c)
        f5_flags.append(is_f5)
        bm_drift.append(dr)
        cb_mask.append(in_cb)
        dates.append("2024-06-28")

    # CSI2000 精确解析 D1 场景：10 买 + 9 正常卖 + 1 涨停 F5 锁死卖
    for _ in range(10):
        _add("CSI2000", "buy_first", 30.0, 12.0, False, 30.0, in_cb=True)
    for _ in range(9):
        _add("CSI2000", "sell_first", -30.0, 12.0, False, 30.0, in_cb=False)
    _add("CSI2000", "sell_first", -230.0, 12.0, True, 30.0, in_cb=True)

    # 覆盖其余 4 个原生池确保 7 大切片均完整具备 by_side 与 d1_drift_f5_decomposition
    for p, dr in (("CSI300", 10.0), ("CSI500", 15.0), ("CSI1000", 20.0), ("NON_INDEX_LIQUID", 25.0)):
        _add(p, "buy", dr, 10.0, False, dr)
        _add(p, "sell", -dr, 10.0, False, dr)

    attr = attribute_seven_universe_slices(
        pool_slice=pools,
        net_edge_lcb_bp=np.asarray(net_bp, dtype=np.float64),
        suggested_order_rmb=np.asarray(orders, dtype=np.float64),
        side=sides,
        regime_source=regimes,
        custom_basket_mask=np.asarray(cb_mask, dtype=bool),
        dates=dates,
        gross_pnl_bp=np.asarray(gross_bp, dtype=np.float64),
        cost_bp=np.asarray(cost_bp, dtype=np.float64),
        net_pnl_bp=np.asarray(net_bp, dtype=np.float64),
        is_f5_locked=np.asarray(f5_flags, dtype=bool),
        window_benchmark_drift_bp=np.asarray(bm_drift, dtype=np.float64),
        entered_mask=np.ones(len(pools), dtype=bool),
    )

    assert tuple(attr.keys()) == MANDATORY_UNIVERSE_SLICES
    for sl_name in MANDATORY_UNIVERSE_SLICES:
        sl = attr[sl_name]
        assert tuple(sl["by_side"].keys()) == D1_SIDE_KEYS
        assert "d1_drift_f5_decomposition" in sl
        for sk in D1_SIDE_KEYS:
            sm = sl["by_side"][sk]
            assert abs((sm["gross_pnl_rmb"] - sm["cost_rmb"]) - sm["net_pnl_rmb"]) < 1e-9
            assert abs((sm["f5_pnl_rmb"] + sm["non_f5_net_pnl_rmb"]) - sm["net_pnl_rmb"]) < 1e-9

    c2k = attr["CSI2000"]
    bf = c2k["by_side"]["buy_first"]
    sf = c2k["by_side"]["sell_first"]
    d1 = c2k["d1_drift_f5_decomposition"]

    assert bf["trade_count"] == 10 and abs(bf["notional_rmb"] - 1_000_000.0) < 1e-9
    assert abs(bf["gross_pnl_bp"] - 30.0) < 1e-9
    assert abs(bf["cost_bp"] - 12.0) < 1e-9
    assert abs(bf["net_pnl_bp"] - 18.0) < 1e-9
    assert bf["f5_locked_count"] == 0 and abs(bf["f5_pnl_contrib_bp"] - 0.0) < 1e-9
    assert abs(bf["window_matched_benchmark_drift_bp"] - 30.0) < 1e-9

    assert sf["trade_count"] == 10 and abs(sf["notional_rmb"] - 1_000_000.0) < 1e-9
    assert abs(sf["gross_pnl_bp"] - (-50.0)) < 1e-9
    assert abs(sf["cost_bp"] - 12.0) < 1e-9
    assert abs(sf["net_pnl_bp"] - (-62.0)) < 1e-9
    assert sf["f5_locked_count"] == 1
    assert abs(sf["f5_mean_pnl_bp"] - (-242.0)) < 1e-9
    assert abs(sf["f5_pnl_contrib_bp"] - (-24.2)) < 1e-9
    assert abs(sf["non_f5_net_pnl_bp"] - (-42.0)) < 1e-9
    assert abs(sf["window_matched_benchmark_drift_bp"] - 30.0) < 1e-9

    assert abs(d1["common_upward_drift_net_bp"] - 40.0) < 1e-9
    assert abs(d1["common_upward_drift_ex_f5_bp"] - 30.0) < 1e-9
    assert abs(d1["half_paired_net_bp"] - (-22.0)) < 1e-9
    assert abs(d1["cost_asymmetry_bp"] - 0.0) < 1e-9
    assert abs(d1["window_matched_benchmark_drift_bp"] - 30.0) < 1e-9
    assert_zero_security_codes(attr)


# =============================================================================
# 22. C③ win32 裸跑预加载守卫：conftest.py + 顶层 import 顺序与原生 LightGBM 冒烟
# =============================================================================

def test_22_c3_win32_bare_import_order_and_conftest_guard() -> None:
    conftest_p = Path(__file__).with_name("conftest.py")
    assert conftest_p.is_file()
    ct_src = conftest_p.read_text(encoding="utf-8")
    assert 'sys.platform == "win32"' in ct_src
    assert "import lightgbm" in ct_src

    self_tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    first_w3_line: int | None = None
    first_np_line: int | None = None
    first_pa_line: int | None = None
    for node in self_tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "research.t0_wave3_synth" and first_w3_line is None:
                    first_w3_line = node.lineno
                if alias.name == "numpy" and first_np_line is None:
                    first_np_line = node.lineno
                if alias.name == "pyarrow" and first_pa_line is None:
                    first_pa_line = node.lineno
    assert first_w3_line is not None and first_np_line is not None and first_pa_line is not None
    assert first_w3_line < first_np_line
    assert first_w3_line < first_pa_line

    assert "lightgbm" in sys.modules
    import lightgbm as lgb

    rng = np.random.default_rng(77)
    X_sm = rng.normal(size=(64, 3)).astype(np.float32)
    y_sm = (X_sm[:, 0] - 0.5 * X_sm[:, 1]).astype(np.float64)
    ds = lgb.Dataset(X_sm, label=y_sm, free_raw_data=True)
    bst = lgb.train(
        {"objective": "regression", "verbosity": -1, "num_threads": 1, "num_leaves": 7, "min_data_in_leaf": 5},
        ds,
        num_boost_round=5,
    )
    preds = bst.predict(X_sm[:4], num_threads=1)
    assert preds.shape == (4,) and np.all(np.isfinite(preds))


# =============================================================================
# 23. P9：|corr|<0.94 去真克隆 + 按相关性连通簇/机制族整组前向验证与尾部稳健准入
# =============================================================================

def test_23_p9_clone_only_dedup_and_cluster_group_admission_preserves_correlated_pair() -> None:
    import lightgbm as lgb

    reg = build_default_feature_registry()
    assert abs(DEFAULT_MAX_INTRA_CORR - 0.94) < 1e-12
    assert abs(DEFAULT_LGBM_FEATURE_FRACTION - 0.75) < 1e-12
    assert abs(DEFAULT_LGBM_LAMBDA_L2 - 10.0) < 1e-12

    # --- 场景 A：r≈0.85 互补信号对 (A, B) 差值含反转拐点 + 真克隆体 (r≈0.99) + 纯噪声 ---
    rng = np.random.default_rng(202612)
    n_days = 40
    rows_per_day = 40
    n = n_days * rows_per_day
    d_idx = np.repeat(np.arange(n_days), rows_per_day)
    m_idx = d_idx.copy()

    z_common = rng.normal(size=n)
    z_orth = rng.normal(size=n)
    feat_a = z_common
    # 令 corr(feat_a, feat_b) ≈ 0.85（严格处于 (0.70, 0.94) 区间）
    feat_b = 0.85 * z_common + np.sqrt(1.0 - 0.85 ** 2) * z_orth
    feat_a_clone = feat_a + rng.normal(0.0, 0.05, size=n)  # corr > 0.99，真克隆必删
    feat_noise = rng.normal(size=n)

    # 真实信号同时依赖 (A+B) 趋势与放大的 (A-B) 反转拐点差值
    y_a = 6.0 * (feat_a + feat_b) + 22.0 * (feat_a - feat_b) + rng.normal(0.0, 1.5, size=n)
    X_a = np.column_stack([feat_a, feat_b, feat_a_clone, feat_noise])
    fnames_a = ["snap_l10_imb", "snap_l5_imb", "snap_l3_imb", "ret_15m_bp"]

    tr_mask = d_idx < 31
    te_mask = d_idx >= 32

    # 因果守卫：未成熟样本越界必须抛 CausalLeakageError
    m_bad = m_idx[tr_mask].copy()
    m_bad[-1] = 31
    with pytest.raises(CausalLeakageError):
        admit_features_mature_fold(
            X=X_a[tr_mask], y=y_a[tr_mask], feature_names=fnames_a,
            day_idx=d_idx[tr_mask], maturity_day_idx=m_bad,
            first_day_k=32, registry=reg, purge_days=1,
        )
    _idx_v3, adm_v3, aud_v3 = admit_features_mature_fold(
        X=X_a[tr_mask], y=y_a[tr_mask], feature_names=fnames_a,
        day_idx=d_idx[tr_mask], maturity_day_idx=m_idx[tr_mask],
        first_day_k=32, registry=reg, purge_days=1,
    )
    assert aud_v3["admission_method"] == "cluster_group_forward_val_and_tail_v3"
    assert aud_v3["single_column_permutation_abolished"] is True
    assert abs(aud_v3["max_intra_corr_threshold"] - 0.94) < 1e-12
    assert aud_v3["dedup_dropped_count"] >= 1
    # 必须完整保留互补对 (A, B)，剔除真克隆体 snap_l3_imb 与纯噪声
    assert "snap_l10_imb" in adm_v3 and "snap_l5_imb" in adm_v3
    assert "snap_l3_imb" not in adm_v3
    assert "ret_15m_bp" not in adm_v3
    assert 0.80 < aud_v3["max_within_family_abs_corr"] < 0.94

    # 对比旧 0.70 阈值（必然砍掉 A/B 之一）与删任一列的单列模型测试集 MSE
    _idx_old, adm_old, _aud_old = admit_features_mature_fold(
        X=X_a[tr_mask], y=y_a[tr_mask], feature_names=fnames_a,
        day_idx=d_idx[tr_mask], maturity_day_idx=m_idx[tr_mask],
        first_day_k=32, registry=reg, purge_days=1, max_family_corr=0.70,
    )
    assert not (("snap_l10_imb" in adm_old) and ("snap_l5_imb" in adm_old))

    def _fit_eval_mse(cols_sel: list[str]) -> float:
        m = Grid18Model(
            registry=reg, purge_days=1, num_boost_round=100,
            num_leaves=15, max_depth=4, learning_rate=0.06,
        )
        m.fit(
            X_a[tr_mask], y_a[tr_mask], fnames_a,
            trigger_kind=np.zeros(int(np.sum(tr_mask)), dtype=np.uint8),
            day_idx=d_idx[tr_mask], maturity_day_idx=m_idx[tr_mask],
            first_day_k=32, force_features=cols_sel, skip_admission=True,
        )
        pred, _ = m.predict(
            X_a[te_mask], fnames_a,
            trigger_kind=np.zeros(int(np.sum(te_mask)), dtype=np.uint8),
        )
        return float(np.mean((y_a[te_mask] - pred) ** 2))

    mse_ab = _fit_eval_mse(["snap_l10_imb", "snap_l5_imb"])
    mse_a_only = _fit_eval_mse(["snap_l10_imb"])
    mse_b_only = _fit_eval_mse(["snap_l5_imb"])
    assert mse_ab < 0.65 * mse_a_only, f"双列 (A,B) MSE={mse_ab:.2f} 未显著优于单列 A MSE={mse_a_only:.2f}"
    assert mse_ab < 0.65 * mse_b_only, f"双列 (A,B) MSE={mse_ab:.2f} 未显著优于单列 B MSE={mse_b_only:.2f}"

    # --- 场景 B1：可观测极端子期解耦对（normal 紧相关 0.96，crash 20% 解耦，总 corr≈0.83）---
    rng_b = np.random.default_rng(202609)
    n_days_b, rpd_b = 45, 40
    nb = n_days_b * rpd_b
    db = np.repeat(np.arange(n_days_b), rpd_b)
    mb = db.copy()
    is_crash = (db % 5 == 4)
    a_b = rng_b.normal(0.0, 1.0, size=nb)
    b_b = np.where(
        is_crash,
        0.55 * a_b + rng_b.normal(0.0, 1.15, size=nb),
        0.96 * a_b + rng_b.normal(0.0, 0.28, size=nb),
    )
    noise_b = rng_b.normal(0.0, 1.0, size=nb)
    corr_ab = float(np.corrcoef(a_b, b_b)[0, 1])
    assert 0.70 < corr_ab < 0.94
    y_b = np.where(
        is_crash,
        24.0 * (b_b - a_b) + rng_b.normal(0.0, 2.0, size=nb),
        6.0 * a_b + rng_b.normal(0.0, 2.5, size=nb),
    )
    X_b = np.column_stack([a_b, b_b, noise_b])
    fnames_b = ["snap_l10_imb", "snap_l5_imb", "ret_15m_bp"]
    tr_b = db < 34
    te_b = db >= 35
    te_crash = te_b & is_crash

    _ib, adm_b, aud_b = admit_features_mature_fold(
        X=X_b[tr_b], y=y_b[tr_b], feature_names=fnames_b,
        day_idx=db[tr_b], maturity_day_idx=mb[tr_b],
        first_day_k=35, registry=reg, purge_days=1,
    )
    assert "snap_l10_imb" in adm_b and "snap_l5_imb" in adm_b
    assert "ret_15m_bp" not in adm_b
    assert any(
        c["admitted"] and ("snap_l10_imb" in c["features"]) and ("snap_l5_imb" in c["features"])
        and c["crash_tercile_mse_gain"] > 0.0
        for c in aud_b["cluster_audits"]
    )

    def _eval_crash_mse(cols_sel: list[str]) -> tuple[float, float]:
        ds_tr = lgb.Dataset(
            X_b[tr_b][:, [fnames_b.index(c) for c in cols_sel]].astype(np.float32),
            label=y_b[tr_b], free_raw_data=True,
        )
        bst = lgb.train(
            {
                "objective": "regression", "num_leaves": 15, "max_depth": 4,
                "learning_rate": 0.06, "feature_fraction": 0.75, "lambda_l2": 10.0,
                "min_data_in_leaf": 20, "verbosity": -1, "num_threads": 1, "deterministic": True, "seed": 9,
            },
            ds_tr, num_boost_round=80,
        )
        pred_te = bst.predict(X_b[te_b][:, [fnames_b.index(c) for c in cols_sel]].astype(np.float32))
        pred_cr = bst.predict(X_b[te_crash][:, [fnames_b.index(c) for c in cols_sel]].astype(np.float32))
        return float(np.mean((y_b[te_b] - pred_te) ** 2)), float(np.mean((y_b[te_crash] - pred_cr) ** 2))

    mse_all_ab, mse_cr_ab = _eval_crash_mse(["snap_l10_imb", "snap_l5_imb"])
    mse_all_a, mse_cr_a = _eval_crash_mse(["snap_l10_imb"])
    mse_all_b, mse_cr_b = _eval_crash_mse(["snap_l5_imb"])
    assert mse_all_ab < 0.50 * mse_all_a and mse_cr_ab < 0.50 * mse_cr_a
    assert mse_all_ab < 0.50 * mse_all_b and mse_cr_ab < 0.50 * mse_cr_b

    # --- 场景 B2：单列排列 MSE 误杀反例（r=0.85 共享因子 + 尾部解耦），v3 按簇完整保留 (A, B) ---
    rng_e = np.random.default_rng(202606)
    n_days_e, rpd_e = 40, 40
    ne = n_days_e * rpd_e
    de = np.repeat(np.arange(n_days_e), rpd_e)
    ze = rng_e.normal(size=ne)
    ea = rng_e.normal(size=ne)
    eb = rng_e.normal(size=ne)
    a_e = np.sqrt(0.85) * ze + np.sqrt(0.15) * ea
    b_e = np.sqrt(0.85) * ze + np.sqrt(0.15) * eb
    noise_e = rng_e.normal(size=ne)
    is_cr_e = (de % 10 == 9)
    y_e = np.where(
        is_cr_e,
        26.0 * (b_e - a_e) + rng_e.normal(0.0, 2.0, size=ne),
        3.5 * ze + rng_e.normal(0.0, 8.0, size=ne),
    )
    X_e = np.column_stack([a_e, b_e, noise_e])
    fnames_e = ["snap_l10_imb", "snap_l5_imb", "ret_15m_bp"]

    core_e = de < 23
    val_e = (de >= 24) & (de < 32)
    bst_e = lgb.train(
        {
            "objective": "regression", "num_leaves": 15, "max_depth": 4,
            "learning_rate": 0.05, "feature_fraction": 1.0, "bagging_fraction": 1.0,
            "lambda_l2": 10.0, "min_data_in_leaf": 20, "verbosity": -1,
            "num_threads": 1, "deterministic": True, "seed": 20261240,
        },
        lgb.Dataset(X_e[core_e].astype(np.float32), label=y_e[core_e], free_raw_data=True),
        num_boost_round=50,
    )
    mse_base_e = float(np.mean((y_e[val_e] - bst_e.predict(X_e[val_e].astype(np.float32))) ** 2))
    prng_e = np.random.default_rng(97)
    Xp_a = X_e[val_e].copy().astype(np.float32)
    Xp_a[:, 0] = Xp_a[prng_e.permutation(len(Xp_a)), 0]
    perm_gain_a = float(np.mean((y_e[val_e] - bst_e.predict(Xp_a)) ** 2)) - mse_base_e
    assert perm_gain_a < 0.0, f"预期单列打乱误杀 A（gain<0），实得 {perm_gain_a:.4f}"

    _ie, adm_e, _aud_e = admit_features_mature_fold(
        X=X_e[de < 32], y=y_e[de < 32], feature_names=fnames_e,
        day_idx=de[de < 32], maturity_day_idx=de[de < 32],
        first_day_k=33, registry=reg, purge_days=1,
    )
    assert "snap_l10_imb" in adm_e and "snap_l5_imb" in adm_e
    assert "ret_15m_bp" not in adm_e


# =============================================================================
# 24. Opus (2)②：CausalRollingStandardizer 保留原生 NaN + Grid18 l2_pre60s_valid_mask
# =============================================================================

def test_24_l2_nan_preserved_for_lgbm_native_missing_and_valid_mask_indicator() -> None:
    rng = np.random.default_rng(20240927)
    n_fit = 400
    raw = rng.normal(loc=10.0, scale=2.0, size=n_fit)
    nan_mask = np.zeros(n_fit, dtype=bool)
    nan_mask[:200] = True
    raw[nan_mask] = np.nan
    d_fit = np.repeat(np.arange(20), 20)

    std = CausalRollingStandardizer(preserve_nan=True).fit(
        raw[:, None], ["l2_pre60s_parent_order_net_buy_ratio"],
        day_idx=d_fit, maturity_day_idx=d_fit, first_day_k=22, purge_days=1,
    )
    # fit 严格使用 nanmedian / nanstd（不被 50% NaN 压低 std）
    assert abs(std.med[0] - float(np.nanmedian(raw))) < 1e-12
    assert abs(std.sd[0] - float(np.nanstd(raw))) < 1e-12

    # transform 对缺失槽保留 np.nan，绝不填成 0.0 中位数
    x_test = np.array([[np.nan], [std.med[0]], [std.med[0] + std.sd[0]], [np.inf]])
    z_test = std.transform(x_test, ["l2_pre60s_parent_order_net_buy_ratio"])
    assert np.isnan(z_test[0, 0]) and np.isnan(z_test[3, 0])
    assert abs(z_test[1, 0] - 0.0) < 1e-12
    assert abs(z_test[2, 0] - 1.0) < 1e-12

    # 模拟 2024-09-27 上交所故障日 17% L2 空槽：缺失行目标均值 -18bp，中性有效行 (z==0) 目标均值 +8bp
    n_days = 24
    rpd = 50
    n = n_days * rpd
    d_idx = np.repeat(np.arange(n_days), rpd)
    is_empty_slot = rng.uniform(0.0, 1.0, size=n) < 0.17
    l2_val = rng.normal(0.0, 1.0, size=n)
    l2_val[is_empty_slot] = np.nan
    vm = (~is_empty_slot).astype(np.float64)
    y = np.where(
        is_empty_slot,
        -18.0 + rng.normal(0.0, 1.5, size=n),
        8.0 + 12.0 * l2_val + rng.normal(0.0, 1.5, size=n),
    )
    X_l2 = l2_val[:, None]
    fnames_l2 = ["l2_pre60s_parent_order_net_buy_ratio"]
    tr = d_idx < 19

    # (A) 携带显式 l2_pre60s_valid_mask + 原生 NaN 保留
    g_mask = Grid18Model(purge_days=1, num_boost_round=60, num_leaves=15, max_depth=4)
    st_mask = g_mask.fit(
        X_l2[tr], y[tr], fnames_l2,
        trigger_kind=np.zeros(int(np.sum(tr)), dtype=np.uint8),
        day_idx=d_idx[tr], maturity_day_idx=d_idx[tr], first_day_k=20,
        l2_pre60s_valid_mask=vm[tr],
        skip_admission=True,
    )
    assert L2_PRE60S_VALID_MASK_COL in st_mask.admitted_cols
    assert st_mask.fold_audit["has_l2_pre60s_valid_mask"] is True
    med_val = float(st_mask.standardizer.med[0])
    X_probe = np.array([[np.nan], [med_val]])
    p_probe_m, _ = g_mask.predict(
        X_probe, fnames_l2,
        trigger_kind=np.zeros(2, dtype=np.uint8),
        l2_pre60s_valid_mask=np.array([0.0, 1.0]),
    )
    assert p_probe_m[0] < -10.0 and p_probe_m[1] > 2.0

    # (B) 不传 valid_mask 时，单靠 preserve_nan=True 仍让 LightGBM 原生缺失分支区分 NaN 与中性 0.0
    g_nan = Grid18Model(purge_days=1, num_boost_round=60, num_leaves=15, max_depth=4)
    g_nan.fit(
        X_l2[tr], y[tr], fnames_l2,
        trigger_kind=np.zeros(int(np.sum(tr)), dtype=np.uint8),
        day_idx=d_idx[tr], maturity_day_idx=d_idx[tr], first_day_k=20,
        skip_admission=True,
    )
    p_probe_nan, _ = g_nan.predict(X_probe, fnames_l2, trigger_kind=np.zeros(2, dtype=np.uint8))
    assert abs(p_probe_nan[0] - p_probe_nan[1]) > 10.0
    assert p_probe_nan[0] < -10.0 and p_probe_nan[1] > 2.0

    # (C) 确认唤醒模型严禁访问 l2_pre60s_valid_mask
    wake_cols = build_default_feature_registry().select_columns_for_regime(
        ["snap_l10_imb", L2_PRE60S_VALID_MASK_COL], "confirmed_wakeup",
    )
    assert wake_cols == ["snap_l10_imb"]
    with pytest.raises(ValueError):
        ConfirmedWakeupModel(purge_days=1).fit(
            np.column_stack([rng.normal(size=100), np.ones(100)]),
            rng.normal(size=100),
            ["snap_l10_imb", L2_PRE60S_VALID_MASK_COL],
            trigger_kind=np.ones(100, dtype=np.uint8),
            day_idx=np.repeat(np.arange(10), 10),
            maturity_day_idx=np.repeat(np.arange(10), 10),
            first_day_k=12,
            force_features=["snap_l10_imb", L2_PRE60S_VALID_MASK_COL],
        )


# =============================================================================
# 25. Opus A1：09:35:05 插件列可得时钟硬闸与分钟/期指 bar_end/fut_avail 对齐断言
# =============================================================================

def test_25_opus_a1_unlock_093505_clock_gate_and_minute_futures_alignment() -> None:
    reg = build_default_feature_registry()
    reg.register_plugin_column("w3_raw130_var_001", family="wangly_130col_stock_variants")
    reg.register_plugin_column("custom_signal_0935", family="plugin_0935")
    assert default_unlock_clock_ns("w3_d130_regime_reopen_age_t1") == UNLOCK_093505_NS
    assert default_unlock_clock_ns("w3_d130_ind_liqcommon_0935") == UNLOCK_093505_NS
    assert default_unlock_clock_ns("w3_d130_auction_imb_rev_0925") == UNLOCK_093505_NS
    assert default_unlock_clock_ns("w3_raw130_var_001") == UNLOCK_093505_NS
    assert default_unlock_clock_ns("custom_signal_0935") == UNLOCK_093505_NS
    assert default_unlock_clock_ns("w3_d130_activity_attention_grain_t1") == 0

    dec_ns = np.array([
        34_260_000_000_000,   # 09:31:00 -> 锁
        34_500_000_000_000,   # 09:35:00 -> 锁
        34_504_999_999_999,   # 09:35:04.999999999 -> 锁
        34_505_000_000_000,   # 09:35:05 -> 解锁
        34_800_000_000_000,   # 09:40:00 -> 解锁
    ], dtype=np.int64)
    prior_names = [
        "w3_d130_activity_attention_grain_t1",
        "w3_d130_regime_reopen_age_t1",
        "w3_d130_ind_liqcommon_0935",
        "w3_raw130_var_001",
        "custom_signal_0935",
    ]
    X_prior = np.arange(1, 26, dtype=np.float64).reshape(5, 5)
    X_base = np.ones((5, 1), dtype=np.float64)
    bar_end = dec_ns.copy()
    # 期指项使用 mi-1 根 bar：在 09:35 截点 fut_avail_ns = bar_end + 5s，但 fut_avail_ns - 60s <= dec_ns 合法
    fut_avail = bar_end + 5 * SECOND_NS
    X_min = np.full((5, 1), 3.14, dtype=np.float64)

    X_gated, all_names, g_audit = join_and_gate_panel_features(
        X_base=X_base,
        base_feature_names=["snap_l10_imb"],
        decision_at_ns=dec_ns,
        registry=reg,
        daily_prior_X=X_prior,
        daily_prior_names=prior_names,
        minute_X=X_min,
        minute_names=["w3_f4_limit_squeeze_vol_hazard"],
        bar_end_ns=bar_end,
        fut_avail_ns=fut_avail,
    )
    assert g_audit["minute_clock_audit"]["passed"] is True
    # t-1 列全时段解锁；5 个 09:35:05 锁列前三行必为 NaN，后两行保留原值
    assert np.all(np.isfinite(X_gated[:, all_names.index("w3_d130_activity_attention_grain_t1")]))
    for col in prior_names[1:]:
        j = all_names.index(col)
        assert np.all(np.isnan(X_gated[:3, j]))
        assert np.all(np.isfinite(X_gated[3:, j]))
        assert g_audit["unlock_gate_masked_counts"][col] == 3
    # w3_f4_limit_squeeze_vol_hazard 绝不被错误的 fut_avail_ns <= dec_ns 规则误杀为全 NaN
    assert np.all(np.isfinite(X_gated[:, all_names.index("w3_f4_limit_squeeze_vol_hazard")]))

    # bar_end_ns > decision_at_ns 与 fut_avail_ns - 60s > decision_at_ns 必须拦截
    with pytest.raises(CausalLeakageError):
        assert_minute_bridge_clock_gate(
            decision_at_ns=dec_ns,
            bar_end_ns=dec_ns + np.array([0, 1, 0, 0, 0], dtype=np.int64),
            fut_avail_ns=fut_avail,
        )
    with pytest.raises(CausalLeakageError):
        assert_minute_bridge_clock_gate(
            decision_at_ns=dec_ns,
            bar_end_ns=dec_ns,
            fut_avail_ns=dec_ns + FUTURES_BAR_LAG_STEP_NS + np.array([0, 0, 1, 0, 0], dtype=np.int64),
        )
    with pytest.raises(CausalLeakageError):
        join_and_gate_panel_features(
            X_base=X_base, base_feature_names=["snap_l10_imb"],
            decision_at_ns=dec_ns, minute_X=X_min,
            minute_names=["w3_f4_limit_squeeze_vol_hazard"],
        )

    # 验证 Grid18Model.fit 接收 decision_at_ns 时自动应用 09:35:05 硬闸且 NaN 保留
    rng = np.random.default_rng(91)
    n = 120
    d_m = np.repeat(np.arange(12), 10)
    dec_m = np.where(np.arange(n) < 40, 34_260_000_000_000, 34_505_000_000_000).astype(np.int64)
    X_m = rng.normal(size=(n, 2))
    y_m = 5.0 * X_m[:, 0] + rng.normal(size=n)
    gm = Grid18Model(registry=reg, purge_days=1, num_boost_round=20)
    st = gm.fit(
        X_m, y_m, ["snap_l10_imb", "w3_d130_ind_liqcommon_0935"],
        trigger_kind=np.zeros(n, dtype=np.uint8),
        day_idx=d_m, maturity_day_idx=d_m, first_day_k=15,
        decision_at_ns=dec_m, skip_admission=True,
    )
    assert st.fold_audit["unlock_gate_masked_counts"]["w3_d130_ind_liqcommon_0935"] == 40


# =============================================================================
# 26. Opus B1：挂载真实 480 格轨 B 标定表 + 冻结 book.json 20 组 + 3m->5m 保守 SE 地板
# =============================================================================

def test_26_opus_b1_real_480cell_track_b_table_board_isolated_lookup_book20_and_3m_fallback(tmp_path: Path) -> None:
    _require_runtime_paths(REAL_BOOK_JSON_PATH, REAL_TRACK_B_WARMUP117D_JSON_PATH)
    adp = TrackBConditionalCostAdapter.from_calibration_json(
        REAL_TRACK_B_WARMUP117D_JSON_PATH,
        book_json_path=REAL_BOOK_JSON_PATH,
    )
    meta = adp.calibration_meta
    assert meta is not None
    assert meta["n_cells_board_ticket_horizon"] == 480
    assert meta["n_cells_board_ticket"] == 96
    assert meta["n_cells"] == 24
    assert meta["ignored_mixed_market_slice_table"] is True
    assert meta["oof_label_days_touched"] == 0
    assert adp.group_count == BOOK_JSON_GROUPS_EXPECTED
    assert resolve_ticket_bucket_label(20_000.0) == "20k"
    assert resolve_ticket_bucket_label(100_000.0) == "100k"
    assert resolve_calibration_horizon("3m") == ("5m", True)
    assert resolve_calibration_horizon("60m") == ("60m", False)

    cs_neu = {"pred_drift_bp": 0.0, "queue_ahead_ratio": 1.0, "ofi_60s": 0.0, "spread_ticks": 1.2}
    # (A) 20k vs 100k 差异化（同 XSHE.00 / CSI300 / 5m / neutral）
    r_20k = adp.estimate(
        market="XSHE", board="00", pool_slice="CSI300", slot_idx=1,
        side="buy", order_rmb=20_000.0, pre_mid=20.0, spread_bp=6.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu,
    )
    r_100k = adp.estimate(
        market="XSHE", board="00", pool_slice="CSI300", slot_idx=1,
        side="buy", order_rmb=100_000.0, pre_mid=20.0, spread_bp=6.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu,
    )
    assert r_20k["calibration_fallback_level"] == "exact_board_ticket_horizon"
    assert r_100k["calibration_fallback_level"] == "exact_board_ticket_horizon"
    assert r_20k["ticket_bucket"] == "20k" and r_100k["ticket_bucket"] == "100k"
    assert r_100k["entry_cost_bp"] > r_20k["entry_cost_bp"]
    assert r_100k["exit_expected_cost_bp"] != r_20k["exit_expected_cost_bp"]
    assert r_100k["total_roundtrip_cost_bp"] > r_20k["total_roundtrip_cost_bp"]

    # (B) 5m vs 60m 差异化（同板块/票面，且验证创业板 20k neutral 5m=maker / 60m=taker 切换）
    r_60m = adp.estimate(
        market="XSHE", board="00", pool_slice="CSI300", slot_idx=1,
        side="buy", order_rmb=20_000.0, pre_mid=20.0, spread_bp=6.0,
        l2_depth_rmb=400_000.0, horizon="60m", cond_state=cs_neu,
    )
    assert r_60m["calibration_fallback_level"] == "exact_board_ticket_horizon"
    assert r_60m["exit_expected_cost_bp"] != r_20k["exit_expected_cost_bp"]
    assert r_60m["total_roundtrip_cost_bp"] != r_20k["total_roundtrip_cost_bp"]

    r_chi_5m = adp.estimate(
        market="XSHE", board="300", pool_slice="CSI2000", slot_idx=1,
        side="buy", order_rmb=20_000.0, pre_mid=20.0, spread_bp=6.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu,
    )
    r_chi_60m = adp.estimate(
        market="XSHE", board="300", pool_slice="CSI2000", slot_idx=1,
        side="buy", order_rmb=20_000.0, pre_mid=20.0, spread_bp=6.0,
        l2_depth_rmb=400_000.0, horizon="60m", cond_state=cs_neu,
    )
    assert r_chi_5m["recommended_exit_mode"] == "maker_then_sweep"
    assert r_chi_60m["recommended_exit_mode"] == "taker_immediate"
    assert r_chi_5m["total_roundtrip_cost_bp"] != r_chi_60m["total_roundtrip_cost_bp"]

    # (C) 同板块 CSI300 vs CSI2000 开仓深度差异化（复用冻结 book.json 20 组 + 0.5-tick 地板）
    for mkt, brd, exp_g300, exp_g2000 in (
        ("XSHE", "00", "XSHE.main.csi300", "XSHE.main.csi2000"),
        ("XSHG", "60", "XSHG.main.csi300", "XSHG.main.csi2000"),
    ):
        a300 = adp.estimate(
            market=mkt, board=brd, pool_slice="CSI300", slot_idx=1,
            side="buy", order_rmb=30_000.0, pre_mid=20.0, spread_bp=6.0,
            l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu,
        )
        a2000 = adp.estimate(
            market=mkt, board=brd, pool_slice="CSI2000", slot_idx=1,
            side="buy", order_rmb=30_000.0, pre_mid=20.0, spread_bp=6.0,
            l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu,
        )
        assert a300["entry_book_group_key"] == exp_g300
        assert a2000["entry_book_group_key"] == exp_g2000
        assert a300["exit_expected_cost_bp"] == a2000["exit_expected_cost_bp"]
        assert a2000["entry_cost_bp"] > a300["entry_cost_bp"] + 4.0
        assert a2000["total_roundtrip_cost_bp"] > a300["total_roundtrip_cost_bp"] + 4.0

    # 验证 20k/30k/50k/100k 单调插值与 0.5-tick 地板
    legacy = LegacyV2FlatTakerCostModel.from_book_json_path(REAL_BOOK_JSON_PATH)
    e_vals = [
        legacy.interpolate_one_way_impact_bp(
            group_key="XSHE.main.csi2000", side="buy", bin_idx=7, order_rmb=q, pre_mid=20.0, spread_bp=4.0,
        )
        for q in (20_000.0, 30_000.0, 50_000.0, 100_000.0)
    ]
    assert e_vals[0] <= e_vals[1] <= e_vals[2] <= e_vals[3]
    # 低价股 2.0 元 0.5-tick 地板 = 0.5 * 0.01 / 2.0 * 1e4 = 25.0 bp
    low_px_imp = legacy.interpolate_one_way_impact_bp(
        group_key="XSHE.main.csi300", side="buy", bin_idx=7, order_rmb=20_000.0, pre_mid=2.0, spread_bp=0.0,
    )
    assert low_px_imp >= 25.0 - 1e-9

    # (D) 严守硬不变量 5：彻底投毒混市场 cells_by_slice_ticket_horizon 后输出必须逐位不变
    raw_doc = json.loads(REAL_TRACK_B_WARMUP117D_JSON_PATH.read_text(encoding="utf-8"))
    poison_doc = json.loads(json.dumps(raw_doc))
    for k_sl in poison_doc["cells_by_slice_ticket_horizon"]:
        poison_doc["cells_by_slice_ticket_horizon"][k_sl]["maker_expected_cost_bp"] = 999.0
        poison_doc["cells_by_slice_ticket_horizon"][k_sl]["taker_expected_cost_bp"] = 999.0
    p_poison = tmp_path / "cal_poison_slice.json"
    p_poison.write_text(json.dumps(poison_doc), encoding="utf-8")
    r_poison = TrackBConditionalCostAdapter.from_calibration_json(
        p_poison, book_json_path=REAL_BOOK_JSON_PATH,
    ).estimate(
        market="XSHE", board="00", pool_slice="CSI300", slot_idx=1,
        side="buy", order_rmb=20_000.0, pre_mid=20.0, spread_bp=6.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu,
    )
    assert r_poison == r_20k

    # (E) 3m 诊断期限显式回退至 5m 标定格并保留保守 SE 地板
    r_3m = adp.estimate(
        market="XSHE", board="00", pool_slice="CSI300", slot_idx=1,
        side="buy", order_rmb=20_000.0, pre_mid=20.0, spread_bp=6.0,
        l2_depth_rmb=400_000.0, horizon="3m", cond_state=cs_neu,
    )
    assert r_3m["calibration_horizon_used"] == "5m"
    assert r_3m["horizon_fallback_applied"] is True
    assert r_3m["calibration_fallback_level"] == "exact_board_ticket_horizon_3m_to_5m"
    assert abs(r_3m["exit_expected_cost_bp"] - r_20k["exit_expected_cost_bp"]) < 1e-12
    assert r_3m["exit_cost_ucb_bp"] >= r_20k["exit_cost_ucb_bp"] - 1e-12
    assert r_3m["exit_cost_ucb_bp"] > r_3m["exit_expected_cost_bp"]

    # 即使 5m 子格 SE=0，3m 回退仍须强制叠加保守 SE 地板
    zero_se_doc = json.loads(json.dumps(raw_doc))
    k_target = "XSHE.00.20k.5m.buy.neutral"
    mu_m = zero_se_doc["cells_by_board_ticket_horizon"][k_target]["maker_expected_cost_bp"]
    zero_se_doc["cells_by_board_ticket_horizon"][k_target]["maker_cost_se_bp"] = 0.0
    zero_se_doc["cells_by_board_ticket_horizon"][k_target]["maker_cost_lcb_bp"] = mu_m
    zero_se_doc["cells_by_board_ticket_horizon"][k_target]["maker_cost_ucb_bp"] = mu_m
    zero_se_doc["cells_by_board_ticket"]["XSHE.00.20k.buy.neutral"]["maker_cost_se_bp"] = 0.0
    zero_se_doc["cells_by_key"]["XSHE.00.buy.neutral"]["maker_cost_se_bp"] = 0.0
    zero_se_doc["global_by_bin"]["neutral"]["maker_cost_se_bp"] = 0.0
    p_zse = tmp_path / "cal_zero_se.json"
    p_zse.write_text(json.dumps(zero_se_doc), encoding="utf-8")
    r_3m_zse = TrackBConditionalCostAdapter.from_calibration_json(
        p_zse, book_json_path=REAL_BOOK_JSON_PATH, diagnostic_3m_se_floor_bp=DEFAULT_3M_SE_FLOOR_BP,
    ).estimate(
        market="XSHE", board="00", pool_slice="CSI300", slot_idx=1,
        side="buy", order_rmb=20_000.0, pre_mid=20.0, spread_bp=6.0,
        l2_depth_rmb=400_000.0, horizon="3m", cond_state=cs_neu,
    )
    assert r_3m_zse["exit_cost_ucb_bp"] >= r_3m_zse["exit_expected_cost_bp"] + 1.64 * DEFAULT_3M_SE_FLOOR_BP - 1e-9

    # (F) 五级保守收缩回退链校验：480 -> 96 -> 24
    sh_doc = json.loads(json.dumps(raw_doc))
    sh_doc["cells_by_board_ticket_horizon"][k_target]["n_obs"] = 3
    p_sh = tmp_path / "cal_shrink_l0.json"
    p_sh.write_text(json.dumps(sh_doc), encoding="utf-8")
    r_sh0 = TrackBConditionalCostAdapter.from_calibration_json(
        p_sh, book_json_path=REAL_BOOK_JSON_PATH,
    ).estimate(
        market="XSHE", board="00", pool_slice="CSI300", slot_idx=1,
        side="buy", order_rmb=20_000.0, pre_mid=20.0, spread_bp=6.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu,
    )
    assert r_sh0["calibration_fallback_level"] == "shrunk_board_ticket_horizon_to_board_ticket"
    assert abs(r_sh0["calibration_shrinkage_weight"] - 0.3) < 1e-12

    sh_doc["cells_by_board_ticket_horizon"].pop(k_target)
    p_sh2 = tmp_path / "cal_fallback_l1.json"
    p_sh2.write_text(json.dumps(sh_doc), encoding="utf-8")
    r_fb1 = TrackBConditionalCostAdapter.from_calibration_json(
        p_sh2, book_json_path=REAL_BOOK_JSON_PATH,
    ).estimate(
        market="XSHE", board="00", pool_slice="CSI300", slot_idx=1,
        side="buy", order_rmb=20_000.0, pre_mid=20.0, spread_bp=6.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu,
    )
    assert r_fb1["calibration_fallback_level"] == "exact_board_ticket"

    sh_doc["cells_by_board_ticket"]["XSHE.00.20k.buy.neutral"]["n_obs"] = 4
    p_sh3 = tmp_path / "cal_shrink_l1.json"
    p_sh3.write_text(json.dumps(sh_doc), encoding="utf-8")
    r_sh1 = TrackBConditionalCostAdapter.from_calibration_json(
        p_sh3, book_json_path=REAL_BOOK_JSON_PATH,
    ).estimate(
        market="XSHE", board="00", pool_slice="CSI300", slot_idx=1,
        side="buy", order_rmb=20_000.0, pre_mid=20.0, spread_bp=6.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu,
    )
    assert r_sh1["calibration_fallback_level"] == "shrunk_board_ticket_to_cell"
    assert abs(r_sh1["calibration_shrinkage_weight"] - 0.4) < 1e-12

    sh_doc["cells_by_board_ticket"].pop("XSHE.00.20k.buy.neutral")
    p_sh4 = tmp_path / "cal_fallback_l2.json"
    p_sh4.write_text(json.dumps(sh_doc), encoding="utf-8")
    r_fb2 = TrackBConditionalCostAdapter.from_calibration_json(
        p_sh4, book_json_path=REAL_BOOK_JSON_PATH,
    ).estimate(
        market="XSHE", board="00", pool_slice="CSI300", slot_idx=1,
        side="buy", order_rmb=20_000.0, pre_mid=20.0, spread_bp=6.0,
        l2_depth_rmb=400_000.0, horizon="5m", cond_state=cs_neu,
    )
    assert r_fb2["calibration_fallback_level"] == "exact_cell"


# =============================================================================
# 27. Step 4.B 16 核改造：掩码 BLAS 相关矩阵、分块标准器、禁 fork 与 SharedMemory 零泄漏
# =============================================================================

def test_masked_blas_pairwise_corr_exact_parity_and_150k_speed() -> None:
    import inspect
    from research.t0_wave3_synth import split_regime_lgbm as srl

    # AST 硬断言：_pairwise_abs_corr_matrix 内不存在双层 Python for 循环
    fn_src = inspect.getsource(srl._pairwise_abs_corr_matrix)
    fn_tree = ast.parse(fn_src)
    nested_fors = [
        node for node in ast.walk(fn_tree)
        if isinstance(node, ast.For) and any(isinstance(sub, ast.For) for sub in ast.walk(node) if sub is not node)
    ]
    assert nested_fors == [], f"检测到禁止的双层 Python 循环: {len(nested_fors)}"

    rng = np.random.default_rng(20261227)
    # 1) 极端混合矩阵：随机 NaN、±inf、1e7 平移、常数列、全 NaN 列、稀疏重叠列 (< min_overlap)
    Z = rng.normal(size=(500, 12))
    Z[:, 0] = 1e7 + 1e-3 * rng.normal(size=500)
    Z[:, 1] = Z[:, 0] * 0.5 + 1e-3 * rng.normal(size=500)
    Z[rng.random((500, 12)) < 0.30] = np.nan
    Z[10, 2] = np.inf
    Z[11, 3] = -np.inf
    Z[:, 9] = 42.0
    Z[:, 10] = np.nan
    Z[:495, 11] = np.nan
    got = srl._pairwise_abs_corr_matrix(Z, min_overlap=10)
    assert got.shape == (12, 12)
    assert np.allclose(got, got.T, atol=0.0)
    assert np.all((got >= 0.0) & (got <= 1.0))
    max_err = 0.0
    for i in range(12):
        assert got[i, i] == pytest.approx(1.0, abs=0.0)
        for j in range(i + 1, 12):
            ref = srl._safe_abs_corr_1d(Z[:, i], Z[:, j], min_overlap=10)
            max_err = max(max_err, abs(float(got[i, j]) - ref))
    assert max_err < 1e-12, f"掩码矩阵乘最大误差 {max_err:.3e} >= 1e-12"

    # 2) 纯有限快速路径精度核验
    Z_fin = rng.normal(size=(400, 8))
    Z_fin[:, 1] = -0.8 * Z_fin[:, 0] + 0.2 * rng.normal(size=400)
    Z_fin[:, 7] = 5.0
    got_fin = srl._pairwise_abs_corr_matrix(Z_fin, min_overlap=10)
    max_err_fin = max(
        abs(float(got_fin[i, j]) - srl._safe_abs_corr_1d(Z_fin[:, i], Z_fin[:, j], min_overlap=10))
        for i in range(8) for j in range(i + 1, 8)
    )
    assert max_err_fin < 1e-12, f"纯有限路径最大误差 {max_err_fin:.3e} >= 1e-12"

    # 3) 99 列 × 150,000 行含随机 NaN 耗时硬门 < 0.5s
    X_big = rng.normal(size=(150_000, 99)).astype(np.float32)
    X_big[rng.random((150_000, 99)) < 0.05] = np.nan
    X_big[:, 96] = 3.0
    X_big[:, 97] = np.nan
    _ = srl._pairwise_abs_corr_matrix(X_big[:1000])
    t0 = time.perf_counter()
    C_big = srl._pairwise_abs_corr_matrix(X_big)
    elapsed = time.perf_counter() - t0
    assert C_big.shape == (99, 99)
    assert C_big[97, 0] == 0.0 and C_big[96, 0] == 0.0 and C_big[97, 97] == 1.0
    assert elapsed < 0.5, f"99×150,000 掩码相关矩阵耗时 {elapsed:.3f}s >= 0.5s"


def test_causal_standardizer_fit_blocked_memory_and_accuracy() -> None:
    import tracemalloc

    rng = np.random.default_rng(20261228)
    n_rows, p = 150_000, 99
    X = rng.normal(loc=1.5, scale=4.0, size=(n_rows, p)).astype(np.float32)
    X[rng.random((n_rows, p)) < 0.03] = np.nan
    X[5, 0] = np.inf
    X[6, 1] = -np.inf
    X[:, 96] = 7.0
    X[:, 97] = np.nan
    snap_before = X[:100, :5].copy()
    d_idx = np.zeros(n_rows, dtype=np.int64)
    fnames = [f"f_{j}" for j in range(p)]

    tracemalloc.start()
    std = CausalRollingStandardizer(preserve_nan=True).fit(
        X, fnames, day_idx=d_idx, maturity_day_idx=d_idx, first_day_k=2, purge_days=1,
    )
    _cur_b, peak_b = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    peak_mib = peak_b / (1024.0 * 1024.0)
    assert peak_mib < 256.0, f"CausalRollingStandardizer.fit 峰值额外内存 {peak_mib:.1f} MiB >= 256 MiB"
    assert np.array_equal(X[:100, :5], snap_before, equal_nan=True)
    assert std.med[97] == 0.0 and std.sd[97] == 1.0
    assert std.med[96] == pytest.approx(7.0, abs=1e-5) and std.sd[96] == 1.0
    for j in (0, 1, 2, 50):
        col = X[:, j].astype(np.float64)
        col = np.where(np.isfinite(col), col, np.nan)
        assert std.med[j] == pytest.approx(float(np.nanmedian(col)), abs=1e-5)
        assert std.sd[j] == pytest.approx(float(np.nanstd(col)), abs=1e-5)


def test_fold_mp_context_forbids_fork_and_shm_zero_leak_normal_and_exception() -> None:
    from multiprocessing import shared_memory
    from research.t0_wave3_synth import split_regime_lgbm as srl

    # 1) 平台启动方式严禁 'fork'
    assert srl.resolve_fold_mp_start_method("linux", ("fork", "forkserver", "spawn")) == "forkserver"
    assert srl.resolve_fold_mp_start_method("linux", ("fork", "spawn")) == "spawn"
    assert srl.resolve_fold_mp_start_method("win32", ("spawn",)) == "spawn"
    with pytest.raises(RuntimeError):
        srl.resolve_fold_mp_start_method("linux", ("fork",))
    ctx = srl.get_safe_fold_mp_context()
    assert ctx.get_start_method() in ("forkserver", "spawn")
    assert ctx.get_start_method() != "fork"

    # 2) AST 扫描 split_regime_lgbm.py 零 get_context('fork')
    src_path = Path(srl.__file__).resolve()
    tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=src_path.name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get_context":
            if node.args and isinstance(node.args[0], ast.Constant):
                assert node.args[0].value != "fork"

    # 3) _SharedArrayPool 异常路径零泄漏
    created_in_err: list[str] = []
    with pytest.raises(RuntimeError, match="forced_pool_err"):
        with srl._SharedArrayPool() as pool:
            spec = pool.put("a", np.arange(100, dtype=np.float32))
            created_in_err.append(spec[0])
            raise RuntimeError("forced_pool_err")
    assert len(created_in_err) == 1
    with pytest.raises(FileNotFoundError):
        shared_memory.SharedMemory(name=created_in_err[0])

    # 4) SplitRegimeSynthPipeline 多进程正常路径：只读挂载且零 SHM 泄漏
    rng = np.random.default_rng(20261229)
    n_days, rpd = 28, 30
    n = n_days * rpd
    d_idx = np.repeat(np.arange(n_days, dtype=np.int64), rpd)
    dates = [f"2024-05-{(d % 28) + 1:02d}" for d in d_idx]
    X = rng.normal(size=(n, 4)).astype(np.float32)
    y = 12.0 * X[:, 0] + rng.normal(0.0, 2.0, size=n)
    fnames = ["snap_l10_imb", "snap_flow_signed_15s", "l2_pre60s_parent_order_net_buy_ratio", "ret_1m_bp"]
    tk = np.zeros(n, dtype=np.uint8)
    cw = np.zeros(n, dtype=bool)
    pipe = SplitRegimeSynthPipeline(
        phase1_warmup_only=True,
        num_boost_round=20,
        early_stopping_rounds=10,
        pava_min_history=5000,
        workers=2,
        threads_per_worker=2,
        seed=77,
    )
    ok_shms: list[str] = []
    out_ok = pipe.fit_predict_expanding_folds(
        X=X, y_resid_bp=y, feature_names=fnames, dates=dates,
        day_idx=d_idx, maturity_day_idx=d_idx, trigger_kind=tk, confirmed_wakeup_mask=cw,
        fold_first_day_indices=[18, 23],
        _shm_names_sink=ok_shms,
    )
    assert out_ok["parallel_audit"]["mp_start_method"] in ("forkserver", "spawn")
    assert len(ok_shms) >= 5
    for nm in ok_shms:
        with pytest.raises(FileNotFoundError):
            shared_memory.SharedMemory(name=nm)
    for fa in out_ok["fold_audits"]:
        if not fa["grid18"].get("skipped"):
            assert fa["grid18"]["worker_shm_readonly_enforced"] is True

    # 5) SplitRegimeSynthPipeline 多进程子进程异常路径：仍须零 SHM 泄漏
    strict_reg = build_default_feature_registry()
    strict_reg.set_authoritative_unlock_map({"snap_l10_imb": 0}, strict=True)
    pipe_err = SplitRegimeSynthPipeline(
        registry=strict_reg,
        phase1_warmup_only=True,
        num_boost_round=10,
        workers=2,
        threads_per_worker=2,
        seed=77,
    )
    err_shms: list[str] = []
    fnames_err = [*fnames[:-1], "unregistered_boom_col"]
    with pytest.raises(CausalLeakageError):
        pipe_err.fit_predict_expanding_folds(
            X=X, y_resid_bp=y, feature_names=fnames_err, dates=dates,
            day_idx=d_idx, maturity_day_idx=d_idx, trigger_kind=tk, confirmed_wakeup_mask=cw,
            fold_first_day_indices=[18, 23],
            decision_at_ns=np.full(n, DECISION_CUTOFFS_NS_V2[1], dtype=np.int64),
            _shm_names_sink=err_shms,
        )
    assert len(err_shms) >= 6
    for nm in err_shms:
        with pytest.raises(FileNotFoundError):
            shared_memory.SharedMemory(name=nm)
