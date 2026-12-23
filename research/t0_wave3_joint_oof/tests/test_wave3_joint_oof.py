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
