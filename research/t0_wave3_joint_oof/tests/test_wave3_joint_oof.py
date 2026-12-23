"""波次 3 Step 4 合流编排器与紧急 4 项 Track C 尺度/校准修复单元测试。"""
from __future__ import annotations

import json
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pyarrow as pa
import pytest

from research.t0_eval_fixture.dev_catalog import assert_zero_security_codes
from research.t0_eval_fixture.eval_kernel import CausalLeakageError, TrialLedger
from research.t0_eval_fixture.execution import FEE_BP
from research.t0_relay_ledger.dynamic_t1_ledger import (
    CashDeficitError,
    DEFAULT_ACK_LAG_NS,
    DEFAULT_BUY_FEE_RATE,
    DEFAULT_SELL_FEE_RATE,
    DynamicT1RelayLedger,
    EQUITY_CONSERVATION_TOL_RMB,
    FillEvent,
    _offset,
)
from research.t0_relay_ledger.portfolio_templates import (
    FORMAL_OOF_ARCHETYPES,
    MANDATORY_PORTFOLIO_SLICES,
    build_formal_oof_archetype_configs,
    generate_synthetic_multiday_universe_and_signals,
    record_wave3_joint_oof_trial_ledgers,
    run_formal_oof_evaluation_matrix,
    scan_warmup_capital_curves,
)
from research.t0_wave2.dual_base_synthesis_v1 import fit_pava_block_hac_lcb
from research.t0_wave3_joint_oof.contracts import (
    DEFAULT_BOOK_JSON_PATH,
    DEFAULT_CLOCK_JSON_PATH,
    DEFAULT_CONTRACTS_JSON_PATH,
    DEFAULT_EVENTS_JSON_PATH,
    DEFAULT_LEDGER_XSHG_W3A_PATH,
    DEFAULT_LEDGER_XSHE_W3A_PATH,
    DEFAULT_TRACK_B_COST_TABLE_PATH,
    DEFAULT_TRIAL_LEDGER_XSHG_INHERITED,
    DEFAULT_TRIAL_LEDGER_XSHE_INHERITED,
    DEFAULT_UNLOCK_MANIFEST_PATH,
    verify_wave3_joint_contracts,
)
from research.t0_wave3_joint_oof.data_loader import (
    MINUTE_NS,
    SECOND_NS,
    _vectorized_align_minute_table,
    build_authoritative_plugin_registry,
)
from research.t0_wave3_joint_oof.orchestrator import _compute_regime_breakdown
from research.t0_wave3_joint_oof.signal_engine import build_ex_fee_entry_exit_prices
from research.t0_wave3_synth.market_drift_guard import MarketDriftHead
from research.t0_wave3_synth.split_regime_lgbm import (
    CausalRollingStandardizer,
    Grid18Model,
    UNLOCK_093000_NS,
    UNLOCK_093505_NS,
    _make_lgb_params,
    _pairwise_abs_corr_matrix,
    _safe_abs_corr_1d,
    estimate_unmodeled_industry_style_se_bp,
    load_authoritative_unlock_manifest,
    resolve_scale_adaptive_lgb_reg,
)
from research.t0_wave3_synth.universe_slice_attrib import (
    LegacyV2FlatTakerCostModel,
    TrackBConditionalCostAdapter,
)


def test_01_live_contracts_ast_zero_raw_parquet_zero_sql_and_ledgers() -> None:
    if not DEFAULT_CONTRACTS_JSON_PATH.is_file():
        pytest.skip("本机任务运行时 JSON 仅在本地 Windows 存在")
    summary = verify_wave3_joint_contracts(
        contracts_json_path=DEFAULT_CONTRACTS_JSON_PATH,
        unlock_manifest_path=DEFAULT_UNLOCK_MANIFEST_PATH,
        xshe_screen_ledger_path=DEFAULT_LEDGER_XSHE_W3A_PATH,
        xshg_screen_ledger_path=DEFAULT_LEDGER_XSHG_W3A_PATH,
        track_b_cost_table_path=DEFAULT_TRACK_B_COST_TABLE_PATH,
        book_json_path=DEFAULT_BOOK_JSON_PATH,
        events_json_path=DEFAULT_EVENTS_JSON_PATH,
        clock_json_path=DEFAULT_CLOCK_JSON_PATH,
        trial_ledger_xshe_path=DEFAULT_TRIAL_LEDGER_XSHE_INHERITED,
        trial_ledger_xshg_path=DEFAULT_TRIAL_LEDGER_XSHG_INHERITED,
    )
    assert summary["verified"] is True
    assert summary["ast_raw_parquet_violations"] == 0
    assert summary["sql_client_imports"] == 0
    assert summary["database_queries"] == 0
    assert summary["admitted_factor_counts"] == {"XSHE": 48, "XSHG": 48}
    assert summary["track_b_n_cells_board_ticket_horizon"] == 480
    assert summary["trial_ledger_pre_check"]["xshe_pre_trial_count"] == 7
    assert summary["trial_ledger_pre_check"]["xshg_pre_trial_count"] == 2
    assert_zero_security_codes(summary)


def test_02_fix1_fix3_large_sample_scaling_maxbin255_and_3seed_ensemble() -> None:
    # 1) 纯定标函数验证 n_train = 250_000 / 10_000_000
    leaf_250k, l2_250k, bin_250k = resolve_scale_adaptive_lgb_reg(250_000)
    assert leaf_250k >= 500 and leaf_250k == 500
    assert l2_250k >= 100.0 and l2_250k == pytest.approx(100.0)
    assert bin_250k == 255

    leaf_10m, l2_10m, bin_10m = resolve_scale_adaptive_lgb_reg(10_000_000)
    assert leaf_10m == 5000
    assert l2_10m == pytest.approx(1000.0)
    assert bin_10m == 255

    params = _make_lgb_params(n_samples=250_000, objective="huber", huber_alpha=25.0)
    assert params["min_data_in_leaf"] >= 500
    assert params["lambda_l2"] >= 100.0
    assert params["max_bin"] == 255
    assert params["objective"] == "huber"

    # 2) 真实 250_000 行微型 2 特征 Grid18Model 拟合：核验审计字段与 3 成员等权均值完全一致
    rng = np.random.default_rng(20261224)
    n_days = 25
    rpd = 10_000
    n = n_days * rpd
    x1 = rng.normal(size=n).astype(np.float32)
    x2 = rng.normal(size=n).astype(np.float32)
    y = (8.0 * x1 - 4.0 * x2 + rng.normal(0.0, 6.0, size=n)).astype(np.float64)
    X = np.column_stack([x1, x2])
    d_idx = np.repeat(np.arange(n_days, dtype=np.int64), rpd)
    tk = np.zeros(n, dtype=np.uint8)
    fnames = ["snap_l10_imb", "snap_flow_signed_15s"]

    m = Grid18Model(
        purge_days=1,
        num_boost_round=60,
        early_stopping_rounds=15,
        num_threads=4,
        seed=42,
    )
    st = m.fit(
        X, y, fnames,
        trigger_kind=tk, day_idx=d_idx, maturity_day_idx=d_idx, first_day_k=n_days + 1,
        skip_admission=True,
    )
    aud = st.fold_audit
    # D_core = 19 天 * 10000 = 190_000 行 >= 100_000
    assert aud["n_core_rows"] >= 100_000
    assert aud["effective_min_data_in_leaf"] >= 500
    assert aud["effective_lambda_l2"] >= 100.0
    assert aud["effective_max_bin"] == 255
    assert aud["ensemble_size"] == 3
    assert len(st.boosters) == 3
    assert len(st.best_iterations) == 3
    assert aud["pava_calibration_source"] == "purged_out_of_core_d_val"
    assert aud["pava_uses_insample_tr_pred"] is False

    # 验证 predict 均值精确等于 3 成员预测等权平均（使用无 PAVA 备份检验原始等权逻辑）
    probe_X = X[:100]
    Z_probe = st.standardizer.transform(probe_X, fnames).astype(np.float32)
    indiv = [b.predict(Z_probe, num_iteration=bi, num_threads=4) for b, bi in zip(st.boosters, st.best_iterations)]
    expected_raw = np.mean(indiv, axis=0)
    saved_pava = st.pava_model
    st.pava_model = None
    got_raw, _ = m.predict(probe_X, fnames, trigger_kind=np.zeros(100, dtype=np.uint8))
    st.pava_model = saved_pava
    assert np.allclose(got_raw, expected_raw, rtol=1e-6, atol=1e-6)


def test_03_fix2_dval_early_stopping_and_purge_gap() -> None:
    rng = np.random.default_rng(7)
    n_days = 30
    rpd = 80
    n = n_days * rpd
    d_idx = np.repeat(np.arange(n_days, dtype=np.int64), rpd)
    X = rng.normal(size=(n, 6)).astype(np.float32)
    # 强信号在前 2 维，后 4 维纯噪声：400 轮必然提前早停
    y = 10.0 * X[:, 0] + rng.normal(0.0, 12.0, size=n)
    fnames = [f"snap_l{k}_imb" for k in (1, 3, 5, 10)] + ["snap_flow_signed_15s", "snap_flow_signed_60s"]

    m = Grid18Model(purge_days=1, num_boost_round=400, early_stopping_rounds=40, num_threads=2, seed=11)
    st = m.fit(
        X, y, fnames,
        trigger_kind=np.zeros(n, dtype=np.uint8),
        day_idx=d_idx, maturity_day_idx=d_idx, first_day_k=31,
        skip_admission=True,
    )
    aud = st.fold_audit
    assert aud["val_first_day_idx"] - 1 == aud["core_limit_day_idx"]
    assert aud["pava_calibration_source"] == "purged_out_of_core_d_val"
    assert aud["pava_uses_insample_tr_pred"] is False
    assert all(1 <= bi < 400 for bi in aud["ensemble_best_iterations"]), aud["ensemble_best_iterations"]


def test_04_fix4_pure_noise_counterexample_insample_pava_vs_ooc_dval_pava() -> None:
    """反例验证：纯高斯噪声高自由度树下，旧样本内 tr_pred PAVA 会虚报正 LCB；新 D_val 真折外 PAVA 压回 <= 0。"""
    rng = np.random.default_rng(20261299)
    n_days = 40
    rpd = 150
    n = n_days * rpd
    d_idx = np.repeat(np.arange(n_days, dtype=np.int64), rpd)
    X = rng.normal(size=(n, 20)).astype(np.float32)
    y = rng.normal(0.0, 20.0, size=n)
    fnames = [f"f_noise_{j}" for j in range(20)]

    # (A) 旧口径反例：用高自由度训练集内预测 tr_pred 拟合 PAVA
    ds_old = lgb.Dataset(X, label=y, free_raw_data=True)
    bst_old = lgb.train(
        {
            "objective": "regression",
            "metric": "l2",
            "num_leaves": 63,
            "max_depth": 8,
            "min_data_in_leaf": 10,
            "learning_rate": 0.1,
            "lambda_l2": 0.0,
            "verbose": -1,
            "num_threads": 2,
            "seed": 123,
            "deterministic": True,
        },
        ds_old,
        num_boost_round=80,
    )
    tr_pred_old = bst_old.predict(X)
    pava_old = fit_pava_block_hac_lcb(
        hist_scores=tr_pred_old,
        hist_y_std=y,
        hist_day_idx=d_idx,
        min_history=200,
        min_block_days=5,
    )
    # 样本内过拟合 PAVA 必然出现虚高正 LCB！
    assert float(np.max(pava_old.block_z_lcb)) > 5.0

    # (B) 新修复口径：purged D_val 真折外早停 + D_val 真折外 PAVA
    m_new = Grid18Model(
        purge_days=1,
        num_boost_round=400,
        early_stopping_rounds=40,
        num_threads=2,
        seed=123,
        pava_min_history=200,
    )
    st_new = m_new.fit(
        X[:5400], y[:5400], fnames,
        trigger_kind=np.zeros(5400, dtype=np.uint8),
        day_idx=d_idx[:5400], maturity_day_idx=d_idx[:5400], first_day_k=37,
        skip_admission=True,
    )
    assert st_new.fold_audit["pava_calibration_source"] == "purged_out_of_core_d_val"
    assert st_new.fold_audit["pava_uses_insample_tr_pred"] is False
    _pred_te, lcb_te_buy = m_new.predict(
        X[5400:], fnames, trigger_kind=np.zeros(600, dtype=np.uint8),
        side=np.full(600, "buy", dtype=object),
    )
    _pred_te_s, lcb_te_sell = m_new.predict(
        X[5400:], fnames, trigger_kind=np.zeros(600, dtype=np.uint8),
        side=np.full(600, "sell", dtype=object),
    )
    # 在纯噪声上真折外 PAVA 必须将买卖两侧虚报 LCB 压回 <= 0
    assert float(np.max(lcb_te_buy)) <= 0.0, f"buy max LCB={float(np.max(lcb_te_buy)):.3f}"
    assert float(np.max(lcb_te_sell)) <= 0.0, f"sell max LCB={float(np.max(lcb_te_sell)):.3f}"


def test_05_fix4_huber_loss_resists_extreme_training_spikes() -> None:
    rng = np.random.default_rng(55)
    n_days = 25
    rpd = 80
    n = n_days * rpd
    d_idx = np.repeat(np.arange(n_days, dtype=np.int64), rpd)
    x1 = rng.normal(size=n).astype(np.float32)
    y_clean = 10.0 * x1 + rng.normal(0.0, 2.0, size=n)
    y_noisy = y_clean.copy()
    # 仅在早期 D_core 样本注入 ±500 bp 极端尖尾
    core_spike_idx = np.flatnonzero(d_idx < 15)[::40]
    y_noisy[core_spike_idx] += rng.choice([-500.0, 500.0], size=len(core_spike_idx))
    X = x1[:, None]
    fnames = ["snap_l10_imb"]

    m_huber = Grid18Model(purge_days=1, num_boost_round=120, use_huber_loss=True, num_threads=2, seed=9)
    st = m_huber.fit(
        X, y_noisy, fnames,
        trigger_kind=np.zeros(n, dtype=np.uint8),
        day_idx=d_idx, maturity_day_idx=d_idx, first_day_k=26,
        skip_admission=True,
    )
    assert st.fold_audit["objective"] == "huber"
    assert st.fold_audit["huber_alpha_core_bp"] >= 15.0
    st.pava_model = None
    p_pos, _ = m_huber.predict(np.array([[1.0]], dtype=np.float32), fnames, trigger_kind=np.zeros(1, dtype=np.uint8))
    p_neg, _ = m_huber.predict(np.array([[-1.0]], dtype=np.float32), fnames, trigger_kind=np.zeros(1, dtype=np.uint8))
    assert p_pos[0] > 5.0 and p_neg[0] < -5.0


def test_06_authoritative_unlock_manifest_overrides_raw130_suffix_and_strict_rejects_unknown() -> None:
    if not DEFAULT_UNLOCK_MANIFEST_PATH.is_file():
        pytest.skip("column_unlock_manifest.json 仅在本地运行时目录存在")
    unlock_map, meta = load_authoritative_unlock_manifest(DEFAULT_UNLOCK_MANIFEST_PATH)
    assert meta["effective_tier_counts"]["unlock_09_35_05"] == 25
    assert unlock_map["overnight_gap_barra_resid_bp"] == UNLOCK_093000_NS
    assert unlock_map["w3_d130_auction_imb_rev_0925"] == UNLOCK_093505_NS

    reg = build_authoritative_plugin_registry(unlock_map, strict=True)
    # 纯 T-1 raw130 列在 0ns 解锁（不被泛 *raw130* 后缀误锁到 09:35:05！）
    assert reg.unlock_clock_of("w3_raw130_var_activity_attention_001_01") == 0
    # 纯 09:25 竞价列在 09:30:00 解锁
    assert reg.unlock_clock_of("w3_raw130_var_auction_imbalance_001_01") == UNLOCK_093000_NS
    # 含开盘 5 分钟信息的列严锁 09:35:05
    assert reg.unlock_clock_of("w3_d130_auction_imb_rev_0925") == UNLOCK_093505_NS
    assert reg.unlock_clock_of("w3_raw130_var_auction_imbalance_001_04") == UNLOCK_093505_NS
    # Opus 接缝 2 约定
    assert reg.unlock_clock_of("overnight_gap_barra_resid_bp") == UNLOCK_093000_NS

    # strict=True 遇未登记列立即报错
    with pytest.raises(CausalLeakageError):
        reg.unlock_clock_of("unregistered_mystery_col_xyz")


def test_07_minute_alignment_and_futures_lag_clock_gate() -> None:
    t_0935 = (9 * 60 + 35) * MINUTE_NS
    t_0936 = (9 * 60 + 36) * MINUTE_NS
    min_tbl = pa.table({
        "code": ["000001", "000001"],
        "bar_end_ns": pa.array([t_0935, t_0936], type=pa.int64()),
        "fut_avail_ns": pa.array([t_0935 + 5 * SECOND_NS, t_0936 + 5 * SECOND_NS], type=pa.int64()),
        "w3_f1_ind_megacap_to_small_spillover_5m_loo_bp": pa.array([1.5, 2.5], type=pa.float32()),
    })
    arr, _b, _f, st = _vectorized_align_minute_table(
        dec_codes=np.array(["000001", "000001"], dtype=object),
        dec_ns=np.array([t_0935, t_0935 + 20 * SECOND_NS], dtype=np.int64),
        dec_is_grid=np.array([True, False], dtype=bool),
        min_table=min_tbl,
        feat_cols=["w3_f1_ind_megacap_to_small_spillover_5m_loo_bp"],
        day_str="2024-06-03",
        spot_check_fn_enabled=True,
    )
    assert st["hit_rows"] == 2
    assert arr[0, 0] == pytest.approx(1.5)
    assert arr[1, 0] == pytest.approx(1.5)

    # 注入 fut_avail_ns - 60s > decision_at_ns 必须抛 CausalLeakageError
    bad_tbl = pa.table({
        "code": ["000001"],
        "bar_end_ns": pa.array([t_0935], type=pa.int64()),
        "fut_avail_ns": pa.array([t_0935 + 65 * SECOND_NS], type=pa.int64()),
        "w3_f1_ind_megacap_to_small_spillover_5m_loo_bp": pa.array([1.5], type=pa.float32()),
    })
    with pytest.raises(CausalLeakageError):
        _vectorized_align_minute_table(
            dec_codes=np.array(["000001"], dtype=object),
            dec_ns=np.array([t_0935], dtype=np.int64),
            dec_is_grid=np.array([True], dtype=bool),
            min_table=bad_tbl,
            feat_cols=["w3_f1_ind_megacap_to_small_spillover_5m_loo_bp"],
            day_str="2024-06-03",
        )


def test_08_fee_bp_single_charge_and_full_overnight_margin_interest() -> None:
    # 1) 零毛收益往返单：实盘账簿只扣一次 FEE_BP (6.8 bp)，绝不双扣 13.6 bp
    in_px, out_px = build_ex_fee_entry_exit_prices(
        market="XSHE",
        side="buy",
        pre_bid1=9.99,
        pre_ask1=10.01,
        entry_next_bid1=9.99,
        entry_next_ask1=10.01,
        entry_buy_sweep_extra_bp=0.0,
        entry_sell_sweep_extra_bp=0.0,
        entry_1m_vwap=10.00,
        exit_ref_px=10.00,
        book_entry_30k_bp=10.0,
        book_entry_100k_bp=10.0,
        exit_expected_cost_bp=2.0,
        limit_down_px=9.00,
        limit_up_px=11.00,
    )
    assert in_px == pytest.approx(10.01)
    assert out_px == pytest.approx(9.998)
    qty = 3000
    ledger_fee = DynamicT1RelayLedger(
        current_date="2024-06-03",
        initial_equity_rmb=1_000_000.0,
        initial_free_cash_rmb=500_000.0,
        initial_settled_shares={"000001": 50_000},
        initial_marks={"000001": 10.0},
        limit_up_prices={"000001": 11.0},
        limit_down_prices={"000001": 9.0},
        charge_full_unpaid_margin_interest=True,
    )
    t0 = _offset("2024-06-03") + (9 * 60 + 35) * MINUTE_NS
    ledger_fee.submit_buy_first_entry(
        order_id="b1", leg_id="l1", code="000001", qty=qty, order_limit_px=10.2,
        t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000, ref_px=10.0,
    )
    fee_in = qty * in_px * DEFAULT_BUY_FEE_RATE
    ledger_fee.on_buy_first_entry_fill(FillEvent("b1", "buy_first_entry", "000001", "buy", t0 + 1_000_000, t0 + 3 * SECOND_NS, t0 + 3 * SECOND_NS + DEFAULT_ACK_LAG_NS, qty, in_px, fee_in))
    ledger_fee.on_buy_first_entry_ack("b1", t0 + 3 * SECOND_NS + DEFAULT_ACK_LAG_NS)
    tx = t0 + 60 * MINUTE_NS
    ledger_fee.submit_buy_first_exit(order_id="x1", leg_id="l1", t_order_send_ns=tx, ref_px=10.0)
    fee_out = qty * out_px * DEFAULT_SELL_FEE_RATE
    ledger_fee.on_buy_first_exit_fill(FillEvent("x1", "buy_first_exit", "000001", "sell", tx, tx + 1_000_000, tx + 1_000_000 + DEFAULT_ACK_LAG_NS, qty, out_px, fee_out))
    ledger_fee.on_buy_first_exit_ack("x1", tx + 1_000_000 + DEFAULT_ACK_LAG_NS)
    eff_fee_bp = ledger_fee.cum_fees_rmb / (qty * 10.0) * 1e4
    assert eff_fee_bp == pytest.approx(FEE_BP, abs=0.05)

    # 2) charge_full_unpaid_margin_interest=True: 对全部未还融资本金计息，unbilled <= 1e-6
    l_m = DynamicT1RelayLedger(
        current_date="2024-06-03",
        initial_equity_rmb=200_000.0,
        initial_free_cash_rmb=0.0,
        initial_settled_shares={"000001": 20_000},
        initial_marks={"000001": 10.0},
        limit_up_prices={"000001": 11.0},
        limit_down_prices={"000001": 9.0},
        intraday_margin_credit_rmb=100_000.0,
        overnight_borrow_apr=0.065,
        charge_full_unpaid_margin_interest=True,
    )
    l_m.submit_sell_first_entry(
        order_id="s1", leg_id="sl1", code="000001", qty=2_000, order_limit_px=9.8,
        t_decision_ns=t0, t_order_send_ns=t0 + 1_000_000, ref_px=10.0,
    )
    assert l_m.margin_borrowed_principal_rmb > 0.0
    ro = l_m.end_of_day_rollover("2024-06-04")
    assert ro["unbilled_overnight_margin_rmb"] <= 1e-6
    assert ro["overnight_margin_interest_rmb"] > 0.0
    assert l_m.max_conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB


def test_09_opus_b1_warmup_gate_degenerate_refs_4regimes_and_trial_ledger(tmp_path: Path) -> None:
    bundle = generate_synthetic_multiday_universe_and_signals(n_days=8, seed=2026)
    # 1) require_real_117d_warmup=True 严拒 8 日合成数据
    with pytest.raises(ValueError):
        scan_warmup_capital_curves(
            dates=bundle["dates"],
            universe=bundle["universe"],
            slice_weights=bundle["slice_weights"],
            signals=bundle["signals"],
            daily_close_marks=bundle["daily_close_marks"],
            daily_limit_ups=bundle["daily_limit_ups"],
            daily_limit_downs=bundle["daily_limit_downs"],
            data_source="synthetic_8d",
            require_real_117d_warmup=True,
        )

    # 2) 退化拐点 (f_fut_star=0, credit_star=0) 自动附加非择优结构对照臂，且不污染主 BH-FDR 家族
    cfgs = build_formal_oof_archetype_configs(
        "CSI300",
        locked_knee={"f_fut_star": 0.0, "credit_star_rmb": 0.0, "curve_b_spot_ratio": 0.95},
        include_100_0_diagnostic=True,
        attach_degenerate_structural_refs=True,
    )
    assert "ARCH2_FIXED_20PCT_REF" in cfgs
    assert "ARCH3_FIXED_30M_REF" in cfgs

    mat = run_formal_oof_evaluation_matrix(
        dates=bundle["dates"],
        universe=bundle["universe"],
        slice_weights=bundle["slice_weights"],
        signals=bundle["signals"],
        daily_close_marks=bundle["daily_close_marks"],
        daily_limit_ups=bundle["daily_limit_ups"],
        daily_limit_downs=bundle["daily_limit_downs"],
        slices=("CSI300",),
        locked_knees_by_slice={"CSI300": {"f_fut_star": 0.0, "credit_star_rmb": 0.0, "curve_b_spot_ratio": 0.95}},
        attach_degenerate_structural_refs=True,
    )
    assert mat["statistics"]["multiple_testing_family_size"] == len(FORMAL_OOF_ARCHETYPES)
    assert mat["arms"]["CSI300__ARCH2_FIXED_20PCT_REF"]["is_non_selecting_structural_ref"] is True
    assert mat["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB

    # 3) 4 大市场体制分段完备覆盖
    fake_dates = ["2024-07-02", "2024-09-30", "2024-11-01", "2025-01-15", "2025-02-20", "2025-06-05"]
    fake_arm = {
        k: [1.0] * len(fake_dates)
        for k in (
            "daily_pure_t0_net_bp",
            "daily_four_col_excess_net_bp",
            "daily_futures_overlay_basis_bp",
            "daily_dynamic_hedge_net_bp",
            "daily_margin_interest_bp",
            "daily_total_pnl_bp",
        )
    }
    reg_bd = _compute_regime_breakdown(fake_dates, {"CSI300__ARCH1_PURE_SPOT_BASE": fake_arm})
    assert sum(v["n_days"] for v in reg_bd.values()) == len(fake_dates)

    # 4) TrialLedger 7->8 / 2->3 原子递增（隔离在 tmp_path）
    p_sz = tmp_path / "tl_xshe.json"
    p_sh = tmp_path / "tl_xshg.json"
    p_sz.write_text(json.dumps({
        "schema": "t0fp.trial_ledger.v1",
        "market": "XSHE", "trial_count": 7, "initial_inherited_trials": 6,
        "recorded_new_trials": 1,
        "trials": [{"wave_id": "prev_w2_xshe", "hypothesis_family": "w2_fam", "trial_number": 7}],
        "stagnation_circuit_breaker": False,
    }), encoding="utf-8")
    p_sh.write_text(json.dumps({
        "schema": "t0fp.trial_ledger.v1",
        "market": "XSHG", "trial_count": 2, "initial_inherited_trials": 1,
        "recorded_new_trials": 1,
        "trials": [{"wave_id": "prev_w1_xshg", "hypothesis_family": "w1_fam", "trial_number": 2}],
        "stagnation_circuit_breaker": False,
    }), encoding="utf-8")
    rec = record_wave3_joint_oof_trial_ledgers(
        xshe_ledger_path=p_sz,
        xshg_ledger_path=p_sh,
        wave_id="unit_test_w3",
        hypothesis_family="unit_test_fam",
        oof_dates=["2024-07-01", "2024-07-02"],
        xshe_neutral_hac={"n_days": 2, "mean_delta_bp": 0.5, "se_bp": 0.3, "t_stat": 1.67, "ci95_low_bp": -0.09, "ci95_high_bp": 1.09},
        xshg_neutral_hac={"n_days": 2, "mean_delta_bp": 0.4, "se_bp": 0.3, "t_stat": 1.33, "ci95_low_bp": -0.19, "ci95_high_bp": 0.99},
        dry_run=False,
    )
    assert rec["post_trial_counts"] == {"XSHE": 8, "XSHG": 3}
    assert_zero_security_codes(rec)


def test_10_se_sqrt_n_days_scaling_and_pairwise_corr_matrix_parity() -> None:
    # 1) 验证 MarketDriftHead.se_bp 与 estimate_unmodeled_industry_style_se_bp 按 1/sqrt(n_days) 缩放
    rng = np.random.default_rng(20261225)
    n_days = 25
    rpd = 40
    n = n_days * rpd
    d_idx = np.repeat(np.arange(n_days, dtype=np.int64), rpd)
    # 每日共同冲击 ~ N(0, 40^2 bp) + 个股特质噪声 ~ N(0, 5^2 bp)
    day_shocks = rng.normal(0.0, 40.0, size=n_days)
    y = day_shocks[d_idx] + rng.normal(0.0, 5.0, size=n)

    ind_se = estimate_unmodeled_industry_style_se_bp(resid_bp=y, day_idx=d_idx, industry_id=None)
    assert 4.0 <= ind_se <= 14.0, f"expected ~8bp SE (not ~40bp std), got {ind_se:.2f}"

    ind_id = np.tile(np.arange(4, dtype=np.int64), n // 4)
    ind_se_grp = estimate_unmodeled_industry_style_se_bp(resid_bp=y, day_idx=d_idx, industry_id=ind_id)
    assert ind_se_grp < 5.0

    mkt_X = rng.normal(size=(n, 3))
    bm = np.full(n, "IM_CSI1000_2000", dtype=object)
    dec_ns = np.full(n, 10 * 3600 * SECOND_NS, dtype=np.int64)
    mdh = MarketDriftHead(purge_days=1).fit(
        mkt_X=mkt_X,
        mkt_ret_h_bp=y,
        benchmark_id=bm,
        day_idx=d_idx,
        maturity_day_idx=d_idx,
        first_day_k=n_days + 1,
        mkt_feat_avail_ns=dec_ns,
        decision_at_ns=dec_ns,
    )
    pred = mdh.predict(
        mkt_X=mkt_X[:5],
        benchmark_id=bm[:5],
        mkt_feat_avail_ns=dec_ns[:5],
        decision_at_ns=dec_ns[:5],
    )
    assert 4.0 <= float(pred.mkt_drift_se_bp[0]) <= 14.0, float(pred.mkt_drift_se_bp[0])

    # 2) 验证向量化 _pairwise_abs_corr_matrix 与逐对 _safe_abs_corr_1d 在混合有限/NaN/常数列下完全一致
    Z = rng.normal(size=(200, 8)).astype(np.float32)
    Z[:, 2] = Z[:, 0] * 0.9 + rng.normal(0.0, 0.1, size=200).astype(np.float32)
    Z[:60, 4] = np.nan
    Z[30:90, 5] = np.nan
    Z[:, 6] = 3.0  # 常数列
    Z[:, 7] = np.nan  # 全 NaN 列
    cm = _pairwise_abs_corr_matrix(Z, min_overlap=10)
    assert cm.shape == (8, 8)
    for i in range(8):
        assert cm[i, i] == pytest.approx(1.0)
        for j in range(i + 1, 8):
            ref = _safe_abs_corr_1d(Z[:, i].astype(np.float64), Z[:, j].astype(np.float64), min_overlap=10)
            assert cm[i, j] == pytest.approx(ref, abs=1e-6)
            assert cm[j, i] == pytest.approx(ref, abs=1e-6)


def test_11_ledger_float64_ulp_buyback_reserve_and_chunked_standardizer() -> None:
    # 1) 复现 1 亿元级 float64 ULP 舍入噪声 (-5e-9 RMB)：须平滑吸收且十项守恒误差 < 1e-6
    ledger = DynamicT1RelayLedger(
        current_date="2024-06-03",
        initial_equity_rmb=100_000_000.0,
        initial_free_cash_rmb=5_000_000.0,
        initial_settled_shares={"000001": 9_500_000},
        initial_marks={"000001": 10.0},
        limit_up_prices={"000001": 11.0},
        limit_down_prices={"000001": 9.0},
    )
    t0 = _offset("2024-06-03") + (9 * 60 + 35) * MINUTE_NS
    ledger.reserved_buyback_cash_rmb = -5e-9
    ledger.free_cash_rmb += 5e-9
    ledger._assert_invariants(t0)
    assert ledger.reserved_buyback_cash_rmb == 0.0
    assert ledger.max_conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB

    # 真实负余额 (-1e-3 RMB，保持 LHS 守恒) 仍须立即触发 CashDeficitError
    ledger.reserved_buyback_cash_rmb = -1e-3
    ledger.free_cash_rmb += 1e-3
    with pytest.raises(CashDeficitError):
        ledger._assert_invariants(t0 + 1_000)

    # 2) 分块向量化 CausalRollingStandardizer.transform 在 float32/float64 + NaN/Inf/常数列下与解析式严格等价
    rng = np.random.default_rng(20261226)
    n_rows = 300_000  # 跨 262_144 chunk 边界
    fnames = ["c0", "c1", "c_const", "c_nan"]
    X_fit = rng.normal(loc=2.0, scale=3.0, size=(2000, 4)).astype(np.float32)
    X_fit[:, 2] = 7.0
    X_fit[:, 3] = np.nan
    d_fit = np.zeros(2000, dtype=np.int64)
    std = CausalRollingStandardizer(clip_z=5.0, preserve_nan=True).fit(
        X_fit, fnames, day_idx=d_fit, maturity_day_idx=d_fit, first_day_k=2, purge_days=1,
    )
    X_test32 = rng.normal(loc=2.0, scale=8.0, size=(n_rows, 4)).astype(np.float32)
    X_test32[:500, 0] = np.nan
    X_test32[500:600, 1] = np.inf
    X_test32[600:700, 1] = -np.inf
    X_test32[:, 2] = 7.0
    X_test32[:, 3] = np.nan
    Z32 = std.transform(X_test32, fnames)
    assert Z32.dtype == np.float32 and Z32.shape == (n_rows, 4)
    ref_0 = np.clip((X_test32[:, 0].astype(np.float64) - std.med[0]) / std.sd[0], -5.0, 5.0)
    assert np.all(np.isnan(Z32[:500, 0]))
    assert np.allclose(Z32[500:, 0], ref_0[500:], atol=1e-5)
    assert np.all(np.isnan(Z32[500:700, 1]))
    assert np.allclose(Z32[:, 2], 0.0, atol=1e-6)
    assert np.all(np.isnan(Z32[:, 3]))

    std_fill = CausalRollingStandardizer(clip_z=5.0, preserve_nan=False).fit(
        X_fit, fnames, day_idx=d_fit, maturity_day_idx=d_fit, first_day_k=2, purge_days=1,
    )
    Z64_fill = std_fill.transform(X_test32[:1000].astype(np.float64), fnames)
    assert Z64_fill.dtype == np.float64
    assert np.all(Z64_fill[:500, 0] == 0.0)
    assert np.all(Z64_fill[500:700, 1] == 0.0)


def test_12_core_budget_and_step4b_watch_max_hours_fail_closed(tmp_path: Path) -> None:
    import os
    from research.t0_wave3_joint_oof.orchestrator import (
        MIN_STEP4B_WATCH_MAX_HOURS,
        compute_nonlinear_308d_oof_projection,
        validate_step4b_watch_max_hours,
    )
    from research.t0_wave3_synth.split_regime_lgbm import (
        SplitRegimeSynthPipeline,
        configure_worker_thread_env,
        validate_core_budget,
    )
    import scripts.run_t0_wave3_joint_oof as cli_mod

    # 1) 核心预算硬锁 1 <= workers * threads_per_worker <= 16
    assert validate_core_budget(4, 4) == (4, 4)
    assert validate_core_budget(1, 16) == (1, 16)
    for bad_w, bad_t in ((4, 6), (1, 24), (0, 4), (4, 0), (-1, 4), (17, 1)):
        with pytest.raises(ValueError):
            validate_core_budget(bad_w, bad_t)
        with pytest.raises(ValueError):
            SplitRegimeSynthPipeline(workers=bad_w, threads_per_worker=bad_t)
    with pytest.raises(ValueError):
        _make_lgb_params(num_threads=24)

    # 2) 线程环境变量显式配置
    applied = configure_worker_thread_env(4)
    assert applied["OMP_NUM_THREADS"] == "4"
    assert applied["OPENBLAS_NUM_THREADS"] == "1"
    assert applied["MKL_NUM_THREADS"] == "1"
    assert applied["OMP_WAIT_POLICY"] == "PASSIVE"
    assert os.environ["OMP_NUM_THREADS"] == "4"
    assert os.environ["OPENBLAS_NUM_THREADS"] == "1"
    assert os.environ["MKL_NUM_THREADS"] == "1"
    assert os.environ["OMP_WAIT_POLICY"] == "PASSIVE"

    # 3) 非线性工期外推与 Step 4.B >= 6.0h 监听上限护栏
    proj = compute_nonlinear_308d_oof_projection(
        load_seconds=50.0,
        ledger_replay_seconds=2.0,
        fit_seconds_by_market={"XSHE": 40.0, "XSHG": 20.0},
        gate_train_rows_by_market={"XSHE": 100_000, "XSHG": 50_000},
        n_gate_load_days=30,
        n_gate_eval_days=4,
        n_gate_mature_days=25,
        oof_fold_mature_days=[100, 120, 140, 160],
        n_full_load_days=425,
        n_oof_days=308,
        gate_horizons_by_market={"XSHE": 1, "XSHG": 1},
        full_horizons_by_market={"XSHE": 3, "XSHG": 2},
    )
    assert proj["oof_fold_mature_days_sum"] == 520
    assert proj["recommended_watch_max_hours"] >= MIN_STEP4B_WATCH_MAX_HOURS
    exp_fit = 40.0 * (520.0 / 25.0) * 3.0 + 20.0 * (520.0 / 25.0) * 2.0
    exp_tot = 50.0 * (425.0 / 30.0) + exp_fit + 2.0 * (308.0 / 4.0)
    assert proj["nonlinear_projected_308d_oof_seconds"] == pytest.approx(exp_tot, abs=0.2)

    assert validate_step4b_watch_max_hours(6.0) == 6.0
    for bad_h in (5.9, 2.0, 0.0, -1.0):
        with pytest.raises(ValueError):
            validate_step4b_watch_max_hours(bad_h)
        with pytest.raises(ValueError):
            cli_mod.build_step4b_launch_plan(
                inputs_dir=tmp_path,
                out_dir=tmp_path / "out",
                workers=4,
                threads_per_worker=4,
                watch_max_hours=bad_h,
            )

    # 4) CLI build-step4b-launch-plan & verify-guard 与 verify_guard_efficiency 联动
    ok_guard_p = tmp_path / "guard_ok.json"
    ok_guard_p.write_text(json.dumps({
        "business_command_timing": {"active_wall_seconds": 180.0},
        "resource_usage": {
            "wall_seconds": 180.0,
            "cpu_usage_seconds": 2160.0,
            "cpu_system_seconds": 120.0,
            "cpu_throttled_seconds": 0.0,
            "average_effective_cores": 12.0,
            "memory_peak_bytes": 4_000_000_000,
            "swap_peak_bytes": 0,
        },
    }), encoding="utf-8")
    plan = cli_mod.build_step4b_launch_plan(
        inputs_dir=tmp_path,
        out_dir=tmp_path / "out",
        workers=4,
        threads_per_worker=4,
        watch_max_hours=6.0,
        guard_json_path=ok_guard_p,
    )
    assert plan["passed"] is True
    assert plan["total_cores"] == 16
    assert "--workers" in plan["step4b_command"] and "--threads-per-worker" in plan["step4b_command"]
    assert cli_mod.main([
        "verify-guard",
        "--guard-json", str(ok_guard_p),
        "--stage", "step4-b-joint-oof",
        "--workers", "4",
        "--threads-per-worker", "4",
        "--watch-max-hours", "6.0",
        "--projected-full-wall-seconds", "3600",
    ]) == 0

    bad_guard_p = tmp_path / "guard_bad.json"
    bad_guard_p.write_text(json.dumps({
        "business_command_timing": {"active_wall_seconds": 600.0},
        "resource_usage": {
            "wall_seconds": 600.0,
            "cpu_usage_seconds": 600.0,
            "cpu_system_seconds": 240.0,
            "cpu_throttled_seconds": 0.0,
            "average_effective_cores": 1.0,
            "memory_peak_bytes": 4_000_000_000,
            "swap_peak_bytes": 0,
        },
    }), encoding="utf-8")
    assert cli_mod.main([
        "verify-guard",
        "--guard-json", str(bad_guard_p),
        "--stage", "step4-b-joint-oof",
        "--workers", "4",
        "--threads-per-worker", "4",
        "--watch-max-hours", "6.0",
        "--projected-full-wall-seconds", "3600",
    ]) == 2


def test_13_fold_mp_context_forbids_fork_across_wave3_packages() -> None:
    import ast
    from research.t0_wave3_synth.split_regime_lgbm import (
        get_safe_fold_mp_context,
        resolve_fold_mp_start_method,
    )

    assert resolve_fold_mp_start_method("linux", ("fork", "forkserver", "spawn")) == "forkserver"
    assert resolve_fold_mp_start_method("linux", ("fork", "spawn")) == "spawn"
    assert resolve_fold_mp_start_method("win32", ("spawn",)) == "spawn"
    with pytest.raises(RuntimeError):
        resolve_fold_mp_start_method("linux", ("fork",))
    ctx = get_safe_fold_mp_context()
    assert ctx.get_start_method() in ("forkserver", "spawn")
    assert ctx.get_start_method() != "fork"

    repo_root = Path(__file__).resolve().parents[3]
    targets = [
        *(repo_root / "research" / "t0_wave3_joint_oof").glob("*.py"),
        *(repo_root / "research" / "t0_wave3_synth").glob("*.py"),
        repo_root / "scripts" / "run_t0_wave3_joint_oof.py",
    ]
    for py_p in targets:
        tree = ast.parse(py_p.read_text(encoding="utf-8"), filename=py_p.name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get_context":
                if node.args and isinstance(node.args[0], ast.Constant):
                    assert node.args[0].value != "fork", f"{py_p.name}:{node.lineno} 禁止调用 get_context('fork')"


def test_14_fold_parallel_workers1_vs_workers2_end_to_end_parity_and_shm_cleanup() -> None:
    from multiprocessing import shared_memory
    from research.t0_wave3_joint_oof.data_loader import MarketPanelBundle
    from research.t0_wave3_joint_oof.signal_engine import generate_market_signals_for_schedule
    from research.t0_wave3_synth.split_regime_lgbm import (
        SplitRegimeSynthPipeline,
        build_default_feature_registry,
    )
    from research.t0_wave3_synth.universe_slice_attrib import (
        SIGNAL_STREAM_V11_COLUMNS,
        build_signal_stream_v11_table,
    )

    if not DEFAULT_BOOK_JSON_PATH.is_file() or not DEFAULT_TRACK_B_COST_TABLE_PATH.is_file():
        pytest.skip("本机轨 B 标定表或 book.json 不存在")

    rng = np.random.default_rng(20261230)
    dates = tuple(f"2024-05-{d:02d}" for d in range(1, 31))  # 30 个 <= 2024-06-28 预热日
    codes_vocab = tuple(f"0000{c:02d}" for c in range(1, 13))
    n_days, n_codes, rpsc = len(dates), len(codes_vocab), 2
    n = n_days * n_codes * rpsc

    day_idx = np.repeat(np.arange(n_days, dtype=np.int32), n_codes * rpsc)
    code_id = np.tile(np.repeat(np.arange(n_codes, dtype=np.int32), rpsc), n_days)
    slot_id = np.tile(np.array([1, 2], dtype=np.uint8), n_days * n_codes)
    # 前一半股票行设为 grid18 (0)，偶数日 slot=2 额外混入确认唤醒行 (1) 以覆盖双体制折并行
    tk = np.where((day_idx % 2 == 0) & (slot_id == 2) & (code_id >= 6), 1, 0).astype(np.uint8)
    dec_ns = np.where(slot_id == 1, (9 * 60 + 45) * MINUTE_NS, (10 * 60 + 30) * MINUTE_NS).astype(np.int64)
    exit_ns = dec_ns + 60 * MINUTE_NS

    fnames = (
        "snap_l10_imb",
        "snap_flow_signed_15s",
        "l2_pre60s_parent_order_net_buy_ratio",
        "ret_1m_bp",
    )
    X = rng.normal(size=(n, len(fnames))).astype(np.float32)
    X[::11, 2] = np.nan  # 注入真实 L2 缺失语义
    l2_vm = np.where(np.isfinite(X[:, 2]), 1.0, 0.0).astype(np.float32)

    # 强方向性收益保证触发 PAVA 非回退校准与有效候选信号发出
    sig_strength = np.where(X[:, 0] > 0.0, 45.0, -45.0) + 12.0 * X[:, 1]
    noise = rng.normal(0.0, 4.0, size=n)
    pre_mid = np.full(n, 10.0, dtype=np.float32)
    pre_bid1 = pre_mid - np.float32(0.01)
    pre_ask1 = pre_mid + np.float32(0.01)
    exit_mid = (10.0 * (1.0 + (sig_strength + noise) * 1e-4)).astype(np.float32)
    state_flags = np.full(n, 1, dtype=np.uint8)  # FLAG_BOOK_VALID

    daily_close_marks = {d: {c: 10.0 for c in codes_vocab} for d in dates}
    daily_turnover_3m = {d: {c: 2_000_000.0 for c in codes_vocab} for d in dates}
    daily_vol_bp = {d: {c: 120.0 for c in codes_vocab} for d in dates}
    daily_depth = {d: {c: 250_000.0 for c in codes_vocab} for d in dates}
    bundle = MarketPanelBundle(
        market="XSHE",
        dates=dates,
        feature_names=fnames,
        X=X,
        l2_valid_mask=l2_vm,
        day_idx=day_idx,
        code_id=code_id,
        codes_vocab=codes_vocab,
        board_code=np.full(n, 2, dtype=np.uint8),
        slot_id=slot_id,
        trigger_kind=tk,
        decision_at_ns=dec_ns,
        state_flags=state_flags,
        pre_bid1=pre_bid1,
        pre_ask1=pre_ask1,
        last_price=pre_mid,
        turnover_1m_rmb=np.full(n, 800_000.0, dtype=np.float32),
        turnover_3m_rmb=np.full(n, 2_000_000.0, dtype=np.float32),
        entry_1m_vwap=pre_mid,
        entry_1m_volume=np.full(n, 80_000.0, dtype=np.float32),
        entry_next_snap_bid1=pre_bid1,
        entry_next_snap_ask1=pre_ask1,
        entry_buy_sweep_extra_bp=np.full(n, 0.5, dtype=np.float32),
        entry_sell_sweep_extra_bp=np.full(n, 0.5, dtype=np.float32),
        spread_bp=np.full(n, 20.0, dtype=np.float32),
        snap_l10_imb=np.where(X[:, 0] >= 0, 0.6, -0.6).astype(np.float32),
        snap_flow_signed_15s=np.where(X[:, 0] >= 0, 0.5, -0.5).astype(np.float32),
        snap_flow_signed_60s=np.zeros(n, dtype=np.float32),
        snap_book_slope_buy=np.full(n, 0.3, dtype=np.float32),
        snap_book_slope_sell=np.full(n, 0.3, dtype=np.float32),
        dist_to_limit_up_bp=np.full(n, 500.0, dtype=np.float32),
        dist_to_limit_down_bp=np.full(n, 500.0, dtype=np.float32),
        beta_20d_mkt=np.ones(n, dtype=np.float32),
        beta_h_by_horizon={"60m": np.ones(n, dtype=np.float32)},
        exit_data_by_horizon={
            "60m": {
                "bid1": (exit_mid - np.float32(0.01)),
                "ask1": (exit_mid + np.float32(0.01)),
                "vwap_1m": exit_mid,
                "next_bid1": (exit_mid - np.float32(0.01)),
                "next_ask1": (exit_mid + np.float32(0.01)),
                "buy_locked": np.zeros(n, dtype=bool),
                "sell_locked": np.zeros(n, dtype=bool),
                "exit_at_ns": exit_ns,
            }
        },
        daily_close_marks=daily_close_marks,
        daily_turnover_3m=daily_turnover_3m,
        daily_vol_bp=daily_vol_bp,
        daily_depth_proxy_rmb=daily_depth,
    )

    # 1) 直接比对 SplitRegimeSynthPipeline 原始 OOF 预测与 PAVA 审计（workers=1 vs workers=2）
    y_dir = (exit_mid.astype(np.float64) / pre_mid.astype(np.float64) - 1.0) * 1e4
    date_strs = np.asarray([dates[int(di)] for di in day_idx], dtype=object)
    reg = build_default_feature_registry()
    cw = tk != 0
    shm_seen: list[str] = []
    pipe_w1 = SplitRegimeSynthPipeline(
        registry=reg, phase1_warmup_only=True, num_boost_round=40, early_stopping_rounds=15,
        pava_min_history=30, workers=1, threads_per_worker=2, seed=20261223,
    )
    pipe_w2 = SplitRegimeSynthPipeline(
        registry=reg, phase1_warmup_only=True, num_boost_round=40, early_stopping_rounds=15,
        pava_min_history=30, workers=2, threads_per_worker=2, seed=20261223,
    )
    r1 = pipe_w1.fit_predict_expanding_folds(
        X=X, y_resid_bp=y_dir, feature_names=fnames, dates=date_strs,
        day_idx=day_idx, maturity_day_idx=day_idx, trigger_kind=tk, confirmed_wakeup_mask=cw,
        fold_first_day_indices=[20, 24, 27], decision_at_ns=dec_ns, l2_pre60s_valid_mask=l2_vm,
    )
    r2 = pipe_w2.fit_predict_expanding_folds(
        X=X, y_resid_bp=y_dir, feature_names=fnames, dates=date_strs,
        day_idx=day_idx, maturity_day_idx=day_idx, trigger_kind=tk, confirmed_wakeup_mask=cw,
        fold_first_day_indices=[20, 24, 27], decision_at_ns=dec_ns, l2_pre60s_valid_mask=l2_vm,
        _shm_names_sink=shm_seen,
    )
    assert np.array_equal(r1["evaluated_mask"], r2["evaluated_mask"])
    ev = r1["evaluated_mask"]
    assert int(np.count_nonzero(ev)) > 0
    for k in ("resid_edge_buy_bp", "resid_edge_buy_lcb_bp", "resid_edge_sell_bp", "resid_edge_sell_lcb_bp"):
        diff = np.max(np.abs(r1[k][ev] - r2[k][ev]))
        assert diff < 1e-12, f"{k} workers=1 vs 2 max_diff={diff:.3e}"
    assert r2["parallel_audit"]["mp_start_method"] in ("forkserver", "spawn")
    assert len(shm_seen) >= 5
    for nm in shm_seen:
        with pytest.raises(FileNotFoundError):
            shared_memory.SharedMemory(name=nm)

    # 2) 端到端 generate_market_signals_for_schedule (workers=1 vs workers=2) + 26 列信号流全一致
    book_entry_model = LegacyV2FlatTakerCostModel.from_book_json_path(DEFAULT_BOOK_JSON_PATH)
    cost_adapter = TrackBConditionalCostAdapter.from_calibration_json(
        DEFAULT_TRACK_B_COST_TABLE_PATH,
        entry_cost_model=book_entry_model,
        enforce_warmup_firewall=True,
        warmup_cutoff_date="2024-06-28",
    )
    pit_members = {
        "csi300_by_snap": {"2024-01-01": set(codes_vocab[:4])},
        "csi500_by_snap": {"2024-01-01": set(codes_vocab[4:8])},
        "csi1000_by_snap": {"2024-01-01": set(codes_vocab[8:12])},
        "csi2000_by_snap": {"2024-01-01": set()},
    }
    lim_up = {d: {c: 11.0 for c in codes_vocab} for d in dates}
    lim_dn = {d: {c: 9.0 for c in codes_vocab} for d in dates}
    fold_starts = [dates[20], dates[24], dates[27]]
    eval_filter = set(dates[20:])

    s1, a1 = generate_market_signals_for_schedule(
        bundle=bundle, horizon="60m", fold_first_dates=fold_starts, eval_dates_filter=eval_filter,
        phase1_warmup_only=True, registry=reg, cost_adapter=cost_adapter,
        book_entry_model=book_entry_model, pit_members=pit_members,
        intraday_1m_series={}, combined_close_marks=daily_close_marks,
        daily_limit_ups=lim_up, daily_limit_downs=lim_dn,
        workers=1, threads_per_worker=2, seed=20261223,
    )
    s2, a2 = generate_market_signals_for_schedule(
        bundle=bundle, horizon="60m", fold_first_dates=fold_starts, eval_dates_filter=eval_filter,
        phase1_warmup_only=True, registry=reg, cost_adapter=cost_adapter,
        book_entry_model=book_entry_model, pit_members=pit_members,
        intraday_1m_series={}, combined_close_marks=daily_close_marks,
        daily_limit_ups=lim_up, daily_limit_downs=lim_dn,
        workers=2, threads_per_worker=2, seed=20261223,
    )
    assert len(s1) > 0, f"预期合成强信号至少发出 1 条候选信号, audit={a1['fold_summary']}"
    assert len(s1) == len(s2)
    assert a1["fold_summary"]["fold_details"] == a2["fold_summary"]["fold_details"]
    assert a2["parallel_config"]["mp_start_method"] in ("forkserver", "spawn")

    def _to_v11_dict(sigs):
        return {col: [getattr(s, col) for s in sigs] for col in SIGNAL_STREAM_V11_COLUMNS}

    t1 = build_signal_stream_v11_table(_to_v11_dict(s1))
    t2 = build_signal_stream_v11_table(_to_v11_dict(s2))
    assert t1.schema.names == list(SIGNAL_STREAM_V11_COLUMNS) and len(SIGNAL_STREAM_V11_COLUMNS) == 26
    for col in SIGNAL_STREAM_V11_COLUMNS:
        c1 = t1[col]
        c2 = t2[col]
        if pa.types.is_floating(c1.type):
            v1 = c1.to_numpy(zero_copy_only=False).astype(np.float64)
            v2 = c2.to_numpy(zero_copy_only=False).astype(np.float64)
            max_d = float(np.max(np.abs(v1 - v2))) if len(v1) else 0.0
            assert max_d < 1e-12, f"26 列信号流 {col} max_diff={max_d:.3e}"
        else:
            assert c1.to_pylist() == c2.to_pylist(), f"26 列信号流非浮点列 {col} 不一致"


def test_99_market_drift_liang_zeger_leverage_se() -> None:
    """Liang-Zeger 按日聚类三明治 SE：常态 bar 紧致 (~8bp)，极端 4σ 外推 bar 杠杆自动放宽 (>2x)。"""
    rng = np.random.default_rng(20261227)
    n_days = 25
    bpd = 16
    n = n_days * bpd
    d_idx = np.repeat(np.arange(n_days, dtype=np.int64), bpd)
    # 模拟真实日内同向期指波动（日内特征正相关，触发按日聚类杠杆放大效应）
    day_x = rng.normal(0.0, 1.0, size=(n_days, 3))
    mkt_X = 0.75 * day_x[d_idx] + 0.65 * rng.normal(0.0, 1.0, size=(n, 3))
    day_shocks = rng.normal(0.0, 40.0, size=n_days)
    y = 3.0 * mkt_X[:, 0] + day_shocks[d_idx] + rng.normal(0.0, 5.0, size=n)
    bm = np.full(n, "IM_CSI1000_2000", dtype=object)
    dec_ns = np.full(n, 10 * 3600 * SECOND_NS, dtype=np.int64)

    mdh = MarketDriftHead(purge_days=1, ridge_alpha=5.0).fit(
        mkt_X=mkt_X,
        mkt_ret_h_bp=y,
        benchmark_id=bm,
        day_idx=d_idx,
        maturity_day_idx=d_idx,
        first_day_k=n_days + 1,
        mkt_feat_avail_ns=dec_ns,
        decision_at_ns=dec_ns,
    )
    X_probe = np.array([
        [0.0, 0.0, 0.0],
        [4.5, -4.5, 4.5],
    ], dtype=np.float64)
    pr = mdh.predict(
        mkt_X=X_probe,
        benchmark_id=bm[:2],
        mkt_feat_avail_ns=dec_ns[:2],
        decision_at_ns=dec_ns[:2],
    )
    se_calm = float(pr.mkt_drift_se_bp[0])
    se_ext = float(pr.mkt_drift_se_bp[1])
    assert 4.0 <= se_calm <= 14.0, f"expected calm SE ~8bp, got {se_calm:.2f}"
    assert se_ext > 2.0 * se_calm, f"expected extreme leverage SE > 2x calm, got {se_ext:.2f} vs {se_calm:.2f}"


def test_100_zerocopy_row_indices_inplace_std_and_external_shm_parity() -> None:
    """零冗余拷贝 row_indices、inplace 标准化、predict_both_sides 与外部 SharedMemory (1/2/4 workers) 等价性。"""
    from multiprocessing import shared_memory
    from research.t0_wave3_synth.split_regime_lgbm import (
        SplitRegimeSynthPipeline,
        _SharedArrayPool,
        build_default_feature_registry,
    )

    rng = np.random.default_rng(20261231)
    n_days, rows_per_day = 28, 36
    n = n_days * rows_per_day
    day_idx = np.repeat(np.arange(n_days, dtype=np.int64), rows_per_day)
    tk = np.where((day_idx % 2 == 0) & (np.arange(n) % 6 >= 4), 1, 0).astype(np.uint8)
    dec_ns = np.where(np.arange(n) % 3 == 0, 34_200_000_000_000, 34_600_000_000_000).astype(np.int64)
    fnames = (
        "snap_l10_imb",
        "snap_flow_signed_15s",
        "l2_pre60s_parent_order_net_buy_ratio",
        "w3_d130_auction_imb_rev_0925",
    )
    X = rng.normal(size=(n, len(fnames))).astype(np.float32)
    X[::13, 2] = np.nan
    X[::17, 1] = np.inf
    l2_vm = np.where(np.isfinite(X[:, 2]), 1.0, 0.0).astype(np.float32)
    y = (
        18.0 * np.nan_to_num(X[:, 0], nan=0.0, posinf=0.0, neginf=0.0)
        + 10.0 * np.nan_to_num(X[:, 1], nan=0.0, posinf=0.0, neginf=0.0)
        + rng.normal(0.0, 5.0, size=n)
    ).astype(np.float64)
    y[5] = np.nan
    reg = build_default_feature_registry()

    # 1) CausalRollingStandardizer.transform(inplace=True) 原地无拷贝且逐位等价
    tr_ok = (day_idx < 20) & np.isfinite(y)
    std = CausalRollingStandardizer(preserve_nan=True).fit(
        X[tr_ok], fnames, day_idx=day_idx[tr_ok], maturity_day_idx=day_idx[tr_ok], first_day_k=21, purge_days=1,
    )
    X_copy_a = X[:200].copy()
    X_copy_b = X[:200].copy()
    z_out = std.transform(X_copy_a, fnames, inplace=False)
    z_in = std.transform(X_copy_b, fnames, inplace=True)
    assert np.shares_memory(z_in, X_copy_b)
    assert not np.shares_memory(z_out, X_copy_a)
    assert np.array_equal(z_out, z_in, equal_nan=True)

    # 2) Grid18Model.fit(row_indices=...) + predict_both_sides 匹配旧路径 (< 1e-12)
    # 同时覆盖 l2_pre60s_valid_mask 独立传入与解锁硬闸、非有限 y
    tr_idx = np.flatnonzero((day_idx < 22) & (tk == 0))
    te_idx = np.flatnonzero((day_idx >= 23) & (tk == 0))
    m_leg = Grid18Model(
        registry=reg, purge_days=1, num_boost_round=35, early_stopping_rounds=12,
        pava_min_history=25, num_threads=2, seed=20261231,
    )
    m_zc = Grid18Model(
        registry=reg, purge_days=1, num_boost_round=35, early_stopping_rounds=12,
        pava_min_history=25, num_threads=2, seed=20261231,
    )
    st_leg = m_leg.fit(
        X[tr_idx], y[tr_idx], fnames, trigger_kind=tk[tr_idx],
        day_idx=day_idx[tr_idx], maturity_day_idx=day_idx[tr_idx],
        first_day_k=23, decision_at_ns=dec_ns[tr_idx], l2_pre60s_valid_mask=l2_vm[tr_idx],
    )
    st_zc = m_zc.fit(
        X, y[tr_idx], fnames, trigger_kind=tk[tr_idx],
        day_idx=day_idx[tr_idx], maturity_day_idx=day_idx[tr_idx],
        first_day_k=23, decision_at_ns=dec_ns[tr_idx], l2_pre60s_valid_mask=l2_vm[tr_idx],
        row_indices=tr_idx, loco_num_threads=1,
    )
    assert st_leg.admitted_cols == st_zc.admitted_cols
    assert st_leg.fold_audit["unlock_gate_masked_counts"] == st_zc.fold_audit["unlock_gate_masked_counts"]
    assert st_leg.fold_audit["has_l2_pre60s_valid_mask"] == st_zc.fold_audit["has_l2_pre60s_valid_mask"]

    pb_leg, pbl_leg = m_leg.predict(
        X[te_idx], fnames, trigger_kind=tk[te_idx],
        side=np.full(len(te_idx), "buy", dtype=object),
        decision_at_ns=dec_ns[te_idx], l2_pre60s_valid_mask=l2_vm[te_idx],
    )
    ps_leg, psl_leg = m_leg.predict(
        X[te_idx], fnames, trigger_kind=tk[te_idx],
        side=np.full(len(te_idx), "sell", dtype=object),
        decision_at_ns=dec_ns[te_idx], l2_pre60s_valid_mask=l2_vm[te_idx],
    )
    pb_zc, pbl_zc, ps_zc, psl_zc = m_zc.predict_both_sides(
        X, fnames, trigger_kind=tk[te_idx],
        decision_at_ns=dec_ns[te_idx], l2_pre60s_valid_mask=l2_vm[te_idx],
        row_indices=te_idx,
    )
    for nm, a, b in (
        ("pb", pb_leg, pb_zc),
        ("pbl", pbl_leg, pbl_zc),
        ("ps", ps_leg, ps_zc),
        ("psl", psl_leg, psl_zc),
    ):
        assert float(np.max(np.abs(a - b))) < 1e-12, f"{nm} parity diff={np.max(np.abs(a - b)):.3e}"

    # 3) 外部共享 x_shm_spec + x_row_map 下 workers=1/2/4（含交错调度与 loco_num_threads=1）严格一致
    keep = np.flatnonzero(np.isfinite(y))
    dates_sub = np.asarray([f"2024-05-{int(d)+1:02d}" for d in day_idx[keep]], dtype=object)
    cw_sub = tk[keep] != 0
    empty_X = np.empty((0, len(fnames)), dtype=np.float32)

    r1 = SplitRegimeSynthPipeline(
        registry=reg, phase1_warmup_only=True, num_boost_round=35, early_stopping_rounds=12,
        pava_min_history=25, workers=1, threads_per_worker=1, seed=20261231,
    ).fit_predict_expanding_folds(
        X=X, y_resid_bp=y[keep], feature_names=fnames, dates=dates_sub,
        day_idx=day_idx[keep], maturity_day_idx=day_idx[keep], trigger_kind=tk[keep],
        confirmed_wakeup_mask=cw_sub, fold_first_day_indices=[18, 22, 25],
        decision_at_ns=dec_ns[keep], l2_pre60s_valid_mask=l2_vm[keep], x_row_map=keep,
    )
    with _SharedArrayPool() as ext_pool:
        x_spec = ext_pool.put("X", X)
        for w, tpw, expect_loco_t in ((2, 2, 2), (4, 2, 2)):
            shm_seen: list[str] = []
            rw = SplitRegimeSynthPipeline(
                registry=reg, phase1_warmup_only=True, num_boost_round=35, early_stopping_rounds=12,
                pava_min_history=25, workers=w, threads_per_worker=tpw, seed=20261231,
            ).fit_predict_expanding_folds(
                X=empty_X, y_resid_bp=y[keep], feature_names=fnames, dates=dates_sub,
                day_idx=day_idx[keep], maturity_day_idx=day_idx[keep], trigger_kind=tk[keep],
                confirmed_wakeup_mask=cw_sub, fold_first_day_indices=[18, 22, 25],
                decision_at_ns=dec_ns[keep], l2_pre60s_valid_mask=l2_vm[keep],
                x_shm_spec=x_spec, x_row_map=keep, _shm_names_sink=shm_seen,
            )
            assert rw["parallel_audit"]["external_x_shm_reused"] is True
            assert rw["parallel_audit"]["schedule_policy"] == "interleaved_heavy_light"
            assert rw["parallel_audit"]["loco_num_threads"] == expect_loco_t
            assert np.array_equal(r1["evaluated_mask"], rw["evaluated_mask"])
            ev = r1["evaluated_mask"]
            assert int(np.count_nonzero(ev)) > 0
            for k in ("resid_edge_buy_bp", "resid_edge_buy_lcb_bp", "resid_edge_sell_bp", "resid_edge_sell_lcb_bp"):
                diff = float(np.max(np.abs(r1[k][ev] - rw[k][ev])))
                assert diff < 1e-12, f"w={w} tpw={tpw} {k} diff={diff:.3e}"
            for nm in shm_seen:
                with pytest.raises(FileNotFoundError):
                    shared_memory.SharedMemory(name=nm)

        # Fix #4: 单任务 (1 fold x 1 regime) + 外部 x_shm_spec + 空 X 不可落入单进程崩溃分支
        grid_only = keep[tk[keep] == 0]
        r_single = SplitRegimeSynthPipeline(
            registry=reg, phase1_warmup_only=True, num_boost_round=35, early_stopping_rounds=12,
            pava_min_history=25, workers=4, threads_per_worker=2, seed=20261231,
        ).fit_predict_expanding_folds(
            X=empty_X, y_resid_bp=y[grid_only], feature_names=fnames,
            dates=np.asarray([f"2024-05-{int(d)+1:02d}" for d in day_idx[grid_only]], dtype=object),
            day_idx=day_idx[grid_only], maturity_day_idx=day_idx[grid_only], trigger_kind=tk[grid_only],
            confirmed_wakeup_mask=np.zeros(len(grid_only), dtype=bool), fold_first_day_indices=[25],
            decision_at_ns=dec_ns[grid_only], l2_pre60s_valid_mask=l2_vm[grid_only],
            x_shm_spec=x_spec, x_row_map=grid_only,
        )
        assert r_single["parallel_audit"]["n_exec_tasks"] == 1
        assert r_single["parallel_audit"]["external_x_shm_reused"] is True
        assert int(np.count_nonzero(r_single["evaluated_mask"])) > 0

        # Fix #3: allocate_empty 直接写入 SharedMemory 并正确清理
        with _SharedArrayPool() as alloc_pool:
            shm_a, spec_a = alloc_pool.allocate_empty("buf", (8, 4), np.float32)
            v_a = np.ndarray(spec_a[1], dtype=np.float32, buffer=shm_a.buf)
            v_a[:] = 1.5
            assert float(v_a.sum()) == 48.0
            del v_a
            alloc_name = spec_a[0]
        with pytest.raises(FileNotFoundError):
            shared_memory.SharedMemory(name=alloc_name)
    with pytest.raises(FileNotFoundError):
        shared_memory.SharedMemory(name=x_spec[0])


def test_101_arch4_multi_instrument_tight_cash_and_mtm_forced_delever_conservation() -> None:
    """ARCH4 多品种动态对冲紧现金比例缩量 + 剧烈反向盯市 CFFEX 强平守恒验证。"""
    day = "2024-06-28"
    d_off = _offset(day)
    t_dec = d_off + 9 * 3600 * SECOND_NS + 35 * 60 * SECOND_NS
    code = "000001.SZ"
    px = 10.0
    base_shares = 40_000
    base_mv = base_shares * px
    free_cash_after_buy_target = 12_000.0
    buy_qty = 24_000  # 240,000 RMB 名义 -> 15% 保证金需要 36,000 RMB > 12,000 RMB
    buy_frozen = buy_qty * px * (1.0 + DEFAULT_BUY_FEE_RATE)
    init_cash = free_cash_after_buy_target + buy_frozen
    init_eq = base_mv + init_cash
    marks_fut = {"IF": 3500.0, "IC": 5000.0, "IM": 5500.0}

    ledger = DynamicT1RelayLedger(
        current_date=day,
        initial_equity_rmb=init_eq,
        initial_free_cash_rmb=init_cash,
        initial_settled_shares={code: base_shares},
        initial_marks={code: px},
        limit_up_prices={code: px * 1.1},
        limit_down_prices={code: px * 0.9},
        allow_intraday_futures_hedge=True,
        intraday_margin_credit_rmb=0.0,
        dynamic_hedge_instruments=[("IF", 0.3), ("IC", 0.3), ("IM", 0.4)],
        dynamic_hedge_initial_marks=marks_fut,
        dynamic_hedge_margin_rate=0.15,
        ack_lag_ns=DEFAULT_ACK_LAG_NS,
    )

    ok, reason = ledger.submit_buy_first_entry(
        order_id="o_b1",
        leg_id="l_b1",
        code=code,
        qty=buy_qty,
        order_limit_px=px,
        t_decision_ns=t_dec,
        t_order_send_ns=t_dec + 1_000_000,
        beta_h=1.0,
    )
    assert ok, f"buy_first_entry failed: {reason}"
    fill_ts = t_dec + 10_000_000
    ack_ts = fill_ts + DEFAULT_ACK_LAG_NS
    ledger.on_buy_first_entry_fill(
        FillEvent(
            order_id="o_b1",
            leg_role="buy_first_entry",
            code=code,
            side="buy",
            t_order_send_ns=t_dec + 1_000_000,
            t_fill_exch_ns=fill_ts,
            t_ack_ns=ack_ts,
            filled_shares=buy_qty,
            fill_px=px,
            fee_rmb=buy_qty * px * DEFAULT_BUY_FEE_RATE,
        )
    )
    ledger.on_buy_first_entry_ack("o_b1", ack_ts)
    assert ledger.free_cash_rmb == pytest.approx(free_cash_after_buy_target, abs=1e-6)

    # 1) 三个对冲品种联合 IM 需求 (~36,000) 远超自由现金 (12,000)，不得重复花费并触发 CashDeficitError
    res_reb = ledger.rebalance_dynamic_hedge(ack_ts, futures_marks=marks_fut)
    assert res_reb["traded"] is True
    assert res_reb["trades_count"] == 3
    assert set(ledger.dynamic_hedge_positions.keys()) == {"IF", "IC", "IM"}
    assert ledger.free_cash_rmb >= 0.0
    assert ledger.futures_initial_margin_rmb > 0.0
    assert ledger.futures_initial_margin_rmb < free_cash_after_buy_target
    snap_after_reb = ledger.snapshot()
    assert abs(snap_after_reb.conservation_err_rmb) < EQUITY_CONSERVATION_TOL_RMB
    assert ledger.assert_exact_spot_mv_audit() < EQUITY_CONSERVATION_TOL_RMB
    assert abs(
        sum(ledger.dynamic_hedge_mtm_pnl_by_instrument.values()) - ledger.cum_dynamic_hedge_gross_mtm_rmb
    ) < EQUITY_CONSERVATION_TOL_RMB
    assert snap_after_reb.dynamic_hedge_net_pnl_rmb == pytest.approx(
        ledger.cum_dynamic_hedge_gross_mtm_rmb - ledger.cum_dynamic_hedge_fees_rmb, abs=1e-9
    )

    # 2) 空头动态对冲遭遇 +8% 剧烈反向跳升且自由现金几乎耗尽 -> CFFEX 等比强平释放 IM，不崩溃且守恒
    prev_im = ledger.futures_initial_margin_rmb
    prev_trades = ledger.dynamic_hedge_trades_count
    prev_dyn_gross = ledger.cum_dynamic_hedge_gross_mtm_rmb
    prev_dyn_slip = ledger.cum_dynamic_hedge_slippage_rmb
    shock_marks = {k: v * 1.08 for k, v in marks_fut.items()}
    res_mtm = ledger.mark_dynamic_hedge_futures(shock_marks, ack_ts + 60 * SECOND_NS, reanchor_initial_margin=True)
    assert res_mtm["delta_mtm_rmb"] < 0.0
    assert ledger.dynamic_hedge_trades_count > prev_trades
    assert ledger.futures_initial_margin_rmb < prev_im
    assert ledger.free_cash_rmb >= 0.0
    assert ledger.futures_variation_cash_rmb >= -EQUITY_CONSERVATION_TOL_RMB

    snap_after_mtm = ledger.snapshot()
    assert abs(snap_after_mtm.conservation_err_rmb) < EQUITY_CONSERVATION_TOL_RMB
    assert ledger.assert_exact_spot_mv_audit() < EQUITY_CONSERVATION_TOL_RMB
    assert abs(
        sum(ledger.dynamic_hedge_mtm_pnl_by_instrument.values()) - ledger.cum_dynamic_hedge_gross_mtm_rmb
    ) < EQUITY_CONSERVATION_TOL_RMB
    assert (ledger.cum_dynamic_hedge_gross_mtm_rmb - prev_dyn_gross) == pytest.approx(
        res_mtm["delta_mtm_rmb"] - (ledger.cum_dynamic_hedge_slippage_rmb - prev_dyn_slip),
        abs=EQUITY_CONSERVATION_TOL_RMB,
    )
    assert snap_after_mtm.dynamic_hedge_net_pnl_rmb == pytest.approx(
        ledger.cum_dynamic_hedge_gross_mtm_rmb - ledger.cum_dynamic_hedge_fees_rmb, abs=1e-9
    )
    assert ledger.cum_dynamic_hedge_fees_rmb > 0.0
    assert ledger.cum_dynamic_hedge_slippage_rmb > 0.0

