from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.ml.baseline_fill_rules import MINUTE
from research.t0_eval_fixture.dev_catalog import assert_zero_security_codes, scan_ast_raw_parquet_violations
from research.t0_eval_fixture.eval_kernel import (
    BookDepthTable,
    CausalLeakageError,
    TrialLedger,
    assert_causal_invariance,
    compute_clean_label,
    eval_kernel_sha256,
)
from research.t0_eval_fixture.wave1_xshe import (
    ARM1A_AUX_FEATURES,
    ARM1B_FEATURES,
    CLOCK_NS,
    FROZEN_DEV_CATALOG_SHA256,
    FROZEN_EVAL_KERNEL_SHA256,
    FROZEN_WAVE_SPEC_SCHEMA_SHA256,
    GRID_16_LABELS,
    HORIZON_KEYS,
    IDX_0931,
    IDX_0935,
    LoadedXsheMarketTensors,
    Stage0HalfSpreadTable,
    assert_frozen_identities,
    build_causal_quote_pair,
    build_paired_delta_and_attribution,
    compute_clean_label_by_slot,
    compute_sliding_prior20d_1m_stats,
    exit_minute_for_horizon,
    extract_arm1b_slot_features_from_causal_bundle,
    precompute_f5_cross_day_tables,
    run_arm1a_clean_0935_baseline,
    run_arm1b_fullday_multiclock_wakeup,
    run_three_day_causal_invariance_suite,
)
from research.t0_eval_fixture.wave_spec_schema import validate_wave_spec


def _synthetic_stage0_book() -> dict:
    cutoffs = [
        "09:20", "09:25", "09:30", "09:31", "09:32", "09:33", "09:34", "09:35", "09:36",
        "09:40", "09:45", "09:50", "09:55", "10:05", "10:20", "10:35", "10:50", "11:05",
        "11:20", "11:29", "11:30", "13:05", "13:25", "13:50", "14:15", "14:35", "14:56", "14:57", "15:00",
    ]
    n_c = len(cutoffs)
    pools = ("csi300", "csi500", "csi1000", "csi2000", "other")
    groups = {}
    for b_idx, b_pref in enumerate(("XSHE.main", "XSHE.chinext")):
        for p_idx, p_name in enumerate(pools):
            base_hs = 4.0 + 1.5 * p_idx - 0.5 * b_idx
            rows = []
            for t_i in range(n_c):
                hs_bp = base_hs + 1.2 * np.exp(-t_i / 8.0)
                imp_bp = hs_bp + 2.0 + 0.4 * p_idx
                rows.append([1000.0, hs_bp * 1e9, 1000.0, imp_bp * 1e9, 1000.0, imp_bp * 1e9, hs_bp, imp_bp, imp_bp])
            groups[f"{b_pref}.{p_name}"] = {
                "columns": [
                    "book.valid",
                    "book.half_spread",
                    "buy.count.1",
                    "buy.cost.1",
                    "sell.count.1",
                    "sell.cost.1",
                    "book.half_spread_bp",
                    "buy.impact_bp.100000",
                    "sell.impact_bp.100000",
                ],
                "values": rows,
            }
    return {
        "cutoffs": cutoffs,
        "q_yuan": [50_000, 100_000, 200_000, 500_000, 1_000_000],
        "scale": 1_000_000,
        "groups": groups,
    }


def _build_synthetic_xshe_tensors() -> tuple[LoadedXsheMarketTensors, tuple[str, ...]]:
    days_list = [
        "2024-04-08", "2024-04-15",
        "2024-05-08", "2024-05-15",
        "2024-06-03", "2024-06-18",
        "2024-07-04", "2024-07-16",
        "2024-08-05", "2024-08-15",
        "2024-09-05", "2024-10-08",
    ]
    days = tuple(days_list)
    oof_days = tuple(d for d in days if d >= "2024-07-01")
    codes = tuple(
        [f"000{100 + i:03d}" for i in range(16)]
        + [f"300{100 + i:03d}" for i in range(16)]
    )
    n_days, n_codes = len(days), len(codes)
    is_chinext = np.array([c.startswith("30") for c in codes], dtype=bool)
    rng = np.random.default_rng(20261222)

    base_px = np.linspace(12.0, 45.0, n_codes)
    l1_prev_close = np.tile(base_px, (n_days, 1))
    l1_open = l1_prev_close * (1.0 + rng.normal(0.0, 0.004, size=(n_days, n_codes)))
    lim_pct = np.where(is_chinext, 0.20, 0.10)[None, :]
    l1_limit_up = np.round(l1_prev_close * (1.0 + lim_pct), 2)
    l1_limit_down = np.round(l1_prev_close * (1.0 - lim_pct), 2)
    l1_volume = np.full((n_days, n_codes), 5_000_000.0, dtype=np.float64)

    # 注入可学习的无前视真实规律：早盘 SZSE344 第 0 列与日内 L2 撤单不平衡驱动后续分钟漂移
    szse344_by_day: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    close_1m = np.empty((n_days, n_codes, 240), dtype=np.float32)
    low_1m = np.empty((n_days, n_codes, 240), dtype=np.float32)
    high_1m = np.empty((n_days, n_codes, 240), dtype=np.float32)
    vol_1m = np.empty((n_days, n_codes, 240), dtype=np.float32)
    amt_1m = np.empty((n_days, n_codes, 240), dtype=np.float32)
    l2_inc = rng.integers(20, 180, size=(n_days, n_codes, 88, 4), dtype=np.int32)

    all_c_idx = np.arange(n_codes, dtype=np.int32)
    for d_i, d in enumerate(days):
        sz = rng.normal(0.0, 1.0, size=(n_codes, 344)).astype(np.float32)
        alpha_open = sz[:, 0].astype(np.float64)  # 严格 <=09:35 已知信号
        szse344_by_day[d] = (all_c_idx.copy(), sz)

        steps = rng.normal(0.0, 0.0012, size=(n_codes, 240))
        # 在 09:36..11:30 注入与 <=09:35 信号一致的正向收益，使得因果模型可学到超出摩擦的真实边际
        steps[:, 5:120] += (alpha_open[:, None] * 0.00055)
        # 在 10:07 制造部分股票异常放量唤醒 (>80bp) 并在后续 15 分钟反转
        shock_stocks = np.arange(0, n_codes, 4)
        steps[shock_stocks, 36] = -0.012
        steps[shock_stocks, 37:55] += 0.0018

        px_path = l1_open[d_i][:, None] * np.exp(np.cumsum(steps, axis=1))
        px_path = np.clip(px_path, l1_limit_down[d_i][:, None] * 1.005, l1_limit_up[d_i][:, None] * 0.995)
        close_1m[d_i] = px_path.astype(np.float32)
        low_1m[d_i] = (px_path * 0.9985).astype(np.float32)
        high_1m[d_i] = (px_path * 1.0015).astype(np.float32)

        v_path = rng.uniform(15_000.0, 45_000.0, size=(n_codes, 240))
        v_path[shock_stocks, 36] *= 8.0
        vol_1m[d_i] = v_path.astype(np.float32)
        amt_1m[d_i] = (v_path * px_path).astype(np.float32)

    adj = np.ones((n_days, n_codes), dtype=np.float64)
    econ_close = close_1m[:, :, -1].astype(np.float64)
    lag_amount = np.full((n_days, n_codes), 1.5e8, dtype=np.float64)
    lag_mcap = np.linspace(3e9, 4e10, n_codes)[None, :].repeat(n_days, axis=0)
    prev_1d = rng.normal(0.0, 80.0, size=(n_days, n_codes))
    prev_5d = rng.normal(0.0, 180.0, size=(n_days, n_codes))
    prev_5d_vol = np.full((n_days, n_codes), 95.0, dtype=np.float64)
    prev_intra = rng.normal(0.0, 70.0, size=(n_days, n_codes))
    ind_vocab = ("SW_ELEC", "SW_MED", "SW_MACH", "SW_COMP")
    ind_code_idx = np.tile(np.arange(n_codes) % len(ind_vocab), (n_days, 1)).astype(np.int32)
    pool_idx = np.tile(np.arange(n_codes) % 5, (n_days, 1)).astype(np.int32)

    fut_ret_1m = rng.normal(0.0, 6.0, size=(n_days, 3, 240))
    fut_ret_5m = rng.normal(0.0, 14.0, size=(n_days, 3, 240))
    fut_open_935 = rng.normal(0.0, 15.0, size=(n_days, 3))
    fut_settle_935 = rng.normal(0.0, 20.0, size=(n_days, 3))

    mu20, sd20 = compute_sliding_prior20d_1m_stats(amt_1m)
    ns_d, ns_c, ns_p, nb_d, nb_c, nb_p, t_mark = precompute_f5_cross_day_tables(
        low_1m, high_1m, vol_1m, amt_1m, l1_limit_down, l1_limit_up, adj, econ_close
    )

    tensors = LoadedXsheMarketTensors(
        days=days,
        oof_days=oof_days,
        codes=codes,
        is_chinext=is_chinext,
        close_1m=close_1m,
        low_1m=low_1m,
        high_1m=high_1m,
        vol_1m=vol_1m,
        amt_1m=amt_1m,
        l2_inc=l2_inc,
        szse344_by_day=szse344_by_day,
        l1_open=l1_open,
        l1_prev_close=l1_prev_close,
        l1_limit_up=l1_limit_up,
        l1_limit_down=l1_limit_down,
        l1_volume=l1_volume,
        adj=adj,
        econ_close=econ_close,
        lag_amount=lag_amount,
        lag_mcap=lag_mcap,
        prev_1d_ret_bp=prev_1d,
        prev_5d_ret_bp=prev_5d,
        prev_5d_vol_bp=prev_5d_vol,
        prev_intraday_bp=prev_intra,
        ind_code_idx=ind_code_idx,
        ind_vocab=ind_vocab,
        pool_idx=pool_idx,
        fut_ret_1m_bp=fut_ret_1m,
        fut_ret_5m_bp=fut_ret_5m,
        fut_open_ret_0935_bp=fut_open_935,
        fut_settle_ret_0935_bp=fut_settle_935,
        mu20_amt_1m=mu20,
        sd20_amt_1m=sd20,
        next_f5_sell_day=ns_d,
        next_f5_sell_clk_ns=ns_c,
        next_f5_sell_vwap_adj=ns_p,
        next_f5_buy_day=nb_d,
        next_f5_buy_clk_ns=nb_c,
        next_f5_buy_vwap_adj=nb_p,
        terminal_mark_adj=t_mark,
    )
    return tensors, ("2024-06-03", "2024-08-15", "2024-10-08")


def test_frozen_kernel_sha256_and_ast_zero_raw_parquet():
    ids = assert_frozen_identities()
    assert ids["eval_kernel_sha256"] == FROZEN_EVAL_KERNEL_SHA256
    assert ids["dev_catalog_sha256"] == FROZEN_DEV_CATALOG_SHA256
    assert ids["wave_spec_schema_sha256"] == FROZEN_WAVE_SPEC_SCHEMA_SHA256
    pkg_root = Path(__file__).resolve().parents[1]
    assert scan_ast_raw_parquet_violations(pkg_root) == []


def test_wave1_xshe_spec_contract_alignment():
    spec_doc = {
        "wave_id": "wave1_xshe_fullday_v1",
        "hypothesis_family": "fullday_multiclock_wakeup_cross_asset",
        "market": "XSHE",
        "boards": ["00", "300"],
        "decision_grid_rule": {
            "mode": "grid_plus_wakeup",
            "cutoffs": list(GRID_16_LABELS),
            "wakeup_rule": "ex_ante_1m_turnover_zscore_gt_2.5_or_abs_ret_gt_80bp_at_le_decision_at",
        },
        "features_added": list(ARM1B_FEATURES[:21]),
        "max_feature_available_rule": {
            "clock_basis": "E_clock_proxy",
            "max_offset_ns": 0,
            "rule": "max_feature_available_at_ns <= decision_at_ns",
        },
        "baseline_ref": {
            "id": "xshe_0935_single_cutoff_clean_kernel_baseline",
            "commit": "f2a5dd952b3d4d7282ae8be316895051d05c37ef",
        },
        "kill_condition": {
            "metric": "neutral_vwap_delta_ci95_low_bp",
            "operator": "<=",
            "threshold": 0.0,
            "max_consecutive_waves": 2,
        },
        "inherited_trial_count": 3,
        "max_date": "2025-09-30",
        "eval_kernel_sha256": FROZEN_EVAL_KERNEL_SHA256,
        "position_mode": "stage2_unit",
    }
    parsed = validate_wave_spec(spec_doc, min_expected_trials=3)
    assert parsed.inherited_trial_count == 3
    assert parsed.boards == ("00", "300")
    assert len(ARM1A_AUX_FEATURES) == 28
    assert len(ARM1B_FEATURES) == 42


def test_stage0_half_spread_table_no_underestimation_and_limit_lock_quotes():
    book_doc = _synthetic_stage0_book()
    sp_tbl = Stage0HalfSpreadTable.from_stage0_book_json(book_doc)
    hs_main_300 = sp_tbl.lookup_bp("00", "300", int(CLOCK_NS[IDX_0935]))
    hs_cx_other = sp_tbl.lookup_bp("300", "other", int(CLOCK_NS[IDX_0931]))
    assert hs_main_300 > 3.5
    assert hs_cx_other > hs_main_300

    # 验证正常报价精确保持实测相对半价差，且涨停/跌停严格置对侧报价为 0
    ref_px = np.array([10.00, 11.00, 9.00, 10.00])
    vol = np.array([1000.0, 0.0, 0.0, 1000.0])
    lo = np.array([9.98, 11.00, 9.00, 9.98])
    hi = np.array([10.02, 11.00, 9.00, 10.02])
    ld = np.array([9.00, 9.00, 9.00, 9.00])
    lu = np.array([11.00, 11.00, 11.00, 11.00])
    hs = np.array([6.5, 6.5, 6.5, 6.5])
    halted = np.array([False, False, False, True])

    b1, a1, bok, aok = build_causal_quote_pair(ref_px, vol, lo, hi, ld, lu, hs, halted)
    mid0 = 0.5 * (b1[0] + a1[0])
    assert 0.5 * (a1[0] - b1[0]) / mid0 * 1e4 == pytest.approx(6.5, rel=1e-9)
    assert bok[0] and aok[0]
    # 涨停锁死：ask1 == 0, ask_ok == False
    assert b1[1] == pytest.approx(11.00) and a1[1] == 0.0 and bok[1] and not aok[1]
    # 跌停锁死：bid1 == 0, bid_ok == False
    assert b1[2] == 0.0 and a1[2] == pytest.approx(9.00) and not bok[2] and aok[2]
    # 停牌：双侧均为 0
    assert b1[3] == 0.0 and a1[3] == 0.0 and not bok[3] and not aok[3]


def test_per_slot_clean_label_bit_identical_to_monolithic():
    rng = np.random.default_rng(99)
    days = [f"2024-06-{d:02d}" for d in (3, 4, 5, 6, 7, 11)]
    slots = ["09:31", "09:35", "10:35", "13:50"]
    rows_per = 16
    d_list, s_list = [], []
    for d in days:
        for s in slots:
            d_list.extend([d] * rows_per)
            s_list.extend([s] * rows_per)
    dates_arr = np.asarray(d_list, dtype=str)
    slots_arr = np.asarray(s_list, dtype=object)
    n = len(dates_arr)

    mid_in = rng.uniform(10.0, 30.0, size=n)
    mid_out = mid_in * (1.0 + rng.normal(0.0, 0.01, size=n))
    ind = np.array([f"IND_{i % 4}" for i in range(n)], dtype=object)
    mcap = rng.normal(10.0, 0.6, size=n)
    b_ok = np.ones(n, dtype=bool)
    a_ok = np.ones(n, dtype=bool)
    b_ok[3] = False  # 触发跨日 F5 顺延
    f5_px = mid_out * 0.94
    f5_mat = np.asarray(dates_arr.copy(), dtype=object)
    f5_mat[3] = "2024-06-06"

    mono = compute_clean_label(
        dates=dates_arr,
        entry_bid1=mid_in * 0.9995,
        entry_ask1=mid_in * 1.0005,
        exit_bid1=mid_out * 0.9995,
        exit_ask1=mid_out * 1.0005,
        exit_bid_ok=b_ok,
        exit_ask_ok=a_ok,
        side="buy",
        slot_keys=slots_arr,
        industry_codes=ind,
        log_mcap=mcap,
        f5_settlement_prices=f5_px,
        f5_maturity_dates=f5_mat,
        terminal_mark_prices=mid_out,
    )
    split = compute_clean_label_by_slot(
        dates=dates_arr,
        entry_bid1=mid_in * 0.9995,
        entry_ask1=mid_in * 1.0005,
        exit_bid1=mid_out * 0.9995,
        exit_ask1=mid_out * 1.0005,
        exit_bid_ok=b_ok,
        exit_ask_ok=a_ok,
        side="buy",
        slot_keys=slots_arr,
        industry_codes=ind,
        log_mcap=mcap,
        adj_ratio=np.ones(n),
        f5_settlement_prices=f5_px,
        f5_maturity_dates=f5_mat,
        terminal_mark_prices=mid_out,
    )
    np.testing.assert_array_equal(mono.gross_clean_bp, split.gross_clean_bp)
    np.testing.assert_array_equal(mono.residual_bp, split.residual_bp)
    np.testing.assert_array_equal(mono.hist20d_slot_vol_bp, split.hist20d_slot_vol_bp)
    np.testing.assert_array_equal(mono.standardized_label, split.standardized_label)
    np.testing.assert_array_equal(mono.maturity_dates, split.maturity_dates)


def test_end_to_end_3day_causal_invariance_and_dual_arm_pipeline(tmp_path: Path):
    tensors, pilot_3 = _build_synthetic_xshe_tensors()
    book_doc = _synthetic_stage0_book()
    sp_tbl = Stage0HalfSpreadTable.from_stage0_book_json(book_doc)
    book_depth = BookDepthTable.from_stage0_book_json(book_doc)

    # 1) 3 代表日因果截断不变性 + 1-tick 投毒负控
    proof = run_three_day_causal_invariance_suite(tensors, sp_tbl, pilot_days=pilot_3)
    assert proof["all_passed"] is True
    assert set(proof["arm1a_0935_checks"]) == set(pilot_3)
    for d in pilot_3:
        assert proof["arm1a_0935_checks"][d]["max_abs_diff_truncation"] == 0.0
        for cut in ("09:31", "09:35", "10:35", "13:50"):
            assert proof["arm1b_multiclock_checks"][d][cut]["max_abs_diff_truncation"] == 0.0
            assert proof["arm1b_multiclock_checks"][d][cut]["poison_1tick_negative_control_caught"] is True

    # 显式负控：在 09:31 偷看 09:35 SZSE344 早盘先验必须立即抛 CausalLeakageError
    from research.t0_eval_fixture.wave1_xshe import build_day_causal_market_bundle

    b_0931, _ = build_day_causal_market_bundle(
        tensors, sp_tbl, 4, morning_prior_by_code=np.linspace(1.0, 10.0, len(tensors.codes))
    )

    def _leaky_0931_prior(data, cut_ns):
        base = extract_arm1b_slot_features_from_causal_bundle(data, cut_ns)[:, 0].copy()
        # 故意无视 available_at_ns <= cut_ns 偷读 row_kind == 5 (09:35 先验)
        rk = np.asarray(data["row_kind"])
        v0 = np.asarray(data["v0"])
        if np.any(rk == 5):
            base = base + v0[rk == 5][: len(base)]
        return base

    with pytest.raises(CausalLeakageError):
        assert_causal_invariance(
            _leaky_0931_prior,
            b_0931,
            int(CLOCK_NS[IDX_0931]),
            time_col="available_at_ns",
            value_cols=("v0", "v1", "v2", "v3", "v4"),
        )

    # 2) Arm 1A + Arm 1B + 配对 HAC 归因 + trial_ledger (3 -> 4) + 零证券代码验收
    lgb_params = {
        "objective": "regression",
        "learning_rate": 0.1,
        "num_leaves": 7,
        "max_depth": 3,
        "min_data_in_leaf": 5,
        "max_bin": 31,
        "seed": 20261222,
        "deterministic": True,
        "force_col_wise": True,
        "verbosity": -1,
        "num_threads": 1,
    }
    arm1a_doc, arm1a_raw, arm1a_priors = run_arm1a_clean_0935_baseline(
        tensors, sp_tbl, book_depth, lgb_params, 15, min_warmup_blocks=1
    )
    arm1b_doc, arm1b_raw = run_arm1b_fullday_multiclock_wakeup(
        tensors, sp_tbl, book_depth, arm1a_priors, lgb_params, 15, min_warmup_blocks=1
    )
    paired_doc = build_paired_delta_and_attribution(arm1a_raw, arm1b_raw, arm1b_doc)

    for h_key in HORIZON_KEYS:
        assert h_key in arm1a_doc["horizons"]
        assert h_key in arm1b_doc["horizons"]
        assert h_key in paired_doc["by_horizon"]
        assert set(arm1a_doc["horizons"][h_key]["board_x_side_cells"]) == {"00_buy", "00_sell", "300_buy", "300_sell"}
        assert set(arm1b_doc["horizons"][h_key]["board_x_side_cells"]) == {"00_buy", "00_sell", "300_buy", "300_sell"}
        assert exit_minute_for_horizon(IDX_0935, h_key) > IDX_0935 + 1

    ledger_path = tmp_path / "trial_ledger.json"
    ledger = TrialLedger(ledger_path, market="XSHE", initial_inherited_trials=3)
    assert ledger.trial_count == 3
    prim = paired_doc["primary_stage2_unit_delta"]
    ledger.record_wave(
        wave_id="wave1_xshe_fullday_v1",
        hypothesis_family="fullday_multiclock_wakeup_cross_asset",
        neutral_hac=prim["neutral_vwap_delta"],
        pessimistic_hac=prim["pessimistic_touch_delta"],
    )
    assert ledger.trial_count == 4
    assert ledger.to_dict()["kernel_sha256"] == eval_kernel_sha256()

    for payload in (proof, arm1a_doc, arm1b_doc, paired_doc, ledger.to_dict()):
        assert_zero_security_codes(payload)
        json.dumps(payload, allow_nan=False)
