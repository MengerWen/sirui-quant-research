"""波次 3 轨 A 双端单元测试：P7 预热防火墙、4 大机制族 1-tick 因果不变性、跨午休隔离、<=T-1 beta_h 与零裸读门禁。"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    scan_ast_raw_parquet_violations,
    scan_source_for_raw_parquet_violations,
)
from research.t0_eval_fixture.eval_kernel import (
    CausalLeakageError,
    assert_causal_invariance,
    compute_clean_label,
)
from research.t0_eval_fixture.terrain import CLOCK
from research.t0_eval_fixture.track_c_xshe import (
    CLOCK_NS,
    FROZEN_DEV_CATALOG_SHA256,
    FROZEN_EVAL_KERNEL_SHA256,
    FROZEN_WAVE_SPEC_SCHEMA_SHA256,
    FUTURES_1M_DELIVERY_LAG_NS,
    IDX_1301,
    assert_frozen_identities,
)
from research.t0_eval_fixture.wave2_c_bridge_exporter import write_parquet_zstd
from research.t0_eval_fixture.wave3_bridge_exporter import (
    BETA_H_COLS,
    D130_COMPOSITE_COLS,
    W3_DAILY_PRIOR_ALL_COLUMNS,
    W3_MINUTE_ALL_COLUMNS,
    W3_MINUTE_ALL_FEATURE_COLUMNS,
    _verify_exported_w3_bridge_dir,
    _verify_exported_w3_raw130_sidecar,
    build_w3_daily_priors_table,
    build_w3_daily_raw130_table,
    compute_causal_concept_peer_weights_day,
    compute_day_w3_minute_features_arrays,
    compute_rolling_intraday_horizon_betas,
    load_wangly_130col_priors,
    lunch_safe_return_bp,
    write_wave3_column_unlock_manifest,
)
from research.t0_eval_fixture.wave3_factor_factory import (
    DEFAULT_CLONE_DROP_ABS_CORR,
    FUTURES_LAG1_OFFSET_NS,
    OOF_FIRST_DATE,
    Stage0MarketHalfSpreadTable,
    UNLOCK_NS_AUCTION_0925,
    UNLOCK_NS_OPEN5M_0935_PLUS5S,
    UNLOCK_NS_PREV_DAY,
    WARMUP_CUTOFF_DATE,
    WAVE3_EVAL_HORIZONS,
    WAVE3_WARMUP_LEDGER_SCHEMA,
    WarmupLabelFirewallError,
    align_wave3_minute_features_to_decisions,
    apply_wave3_feature_availability_gate,
    assert_phase1_warmup_label_firewall,
    column_unlock_ns_map,
    exit_minute_for_horizon_w3,
    fold_admission_fn,
    screen_warmup_orthogonal_factors,
)


def _warmup_bdays(n: int = 30) -> list[str]:
    all_w = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2024-01-02", WARMUP_CUTOFF_DATE)]
    return all_w[:n]


def _make_synthetic_day_inputs(n_sub: int = 24, seed: int = 20261223, market: str = "XSHE"):
    rng = np.random.default_rng(seed)
    prefix = "00" if market == "XSHE" else "60"
    codes = [f"{prefix}{1000 + i:04d}" for i in range(n_sub)]
    base_px = np.linspace(10.0, 50.0, n_sub)
    steps = rng.normal(0.0, 0.0018, size=(n_sub, 240))
    close_1m = base_px[:, None] * np.cumprod(1.0 + steps, axis=1)
    low_1m = close_1m * (1.0 - rng.uniform(0.0002, 0.0020, size=(n_sub, 240)))
    high_1m = close_1m * (1.0 + rng.uniform(0.0002, 0.0020, size=(n_sub, 240)))
    vol_1m = rng.uniform(5_000.0, 50_000.0, size=(n_sub, 240))
    amt_1m = vol_1m * close_1m
    l1_open = base_px.copy()
    l1_lu = base_px * 1.10
    l1_ld = base_px * 0.90
    lag_amount = rng.uniform(5e7, 5e8, size=n_sub)
    lag_mcap = rng.uniform(2e9, 8e10, size=n_sub)
    ind_codes = np.array([i % 3 for i in range(n_sub)], dtype=np.int32)
    pool_idx = np.array([i % 5 for i in range(n_sub)], dtype=np.int32)
    beta_h_5m = rng.uniform(0.6, 1.4, size=n_sub)
    fut_ret_5m = rng.normal(0.0, 12.0, size=(3, 240))
    g18_vol = rng.uniform(20.0, 60.0, size=(n_sub, 18))
    peer_idx = np.full((n_sub, 3), -1, dtype=np.int32)
    peer_w = np.zeros((n_sub, 3), dtype=np.float32)
    for i in range(n_sub):
        p_cands = [j for j in range(n_sub) if ind_codes[j] != ind_codes[i]][:3]
        peer_idx[i, : len(p_cands)] = p_cands
        peer_w[i, : len(p_cands)] = 1.0 / len(p_cands)
    return dict(
        day_str="2024-06-03",
        codes=codes,
        close_1m=close_1m,
        low_1m=low_1m,
        high_1m=high_1m,
        vol_1m=vol_1m,
        amt_1m=amt_1m,
        l1_open=l1_open,
        l1_limit_up=l1_lu,
        l1_limit_down=l1_ld,
        lag_amount=lag_amount,
        lag_mcap=lag_mcap,
        ind_codes=ind_codes,
        pool_idx=pool_idx,
        beta_h_5m=beta_h_5m,
        fut_ret_5m_bp=fut_ret_5m,
        grid18_vol20_15m_bp=g18_vol,
        concept_peer_idx=peer_idx,
        concept_peer_weights=peer_w,
    )


def test_frozen_sha256_and_ast_zero_raw_parquet_gate():
    ids = assert_frozen_identities(enforce_book_sha=False)
    assert ids["eval_kernel_sha256"] == FROZEN_EVAL_KERNEL_SHA256
    assert ids["dev_catalog_sha256"] == FROZEN_DEV_CATALOG_SHA256
    assert ids["wave_spec_schema_sha256"] == FROZEN_WAVE_SPEC_SCHEMA_SHA256

    pkg_root = Path(__file__).resolve().parents[1]
    assert scan_ast_raw_parquet_violations(pkg_root) == []

    cli_path = pkg_root.parents[1] / "scripts" / "run_wave3_track_a_factors.py"
    assert scan_source_for_raw_parquet_violations(
        cli_path.read_text(encoding="utf-8"), rel_path="scripts/run_wave3_track_a_factors.py"
    ) == []


def test_p7_warmup_label_firewall_blocks_oof_and_dedups_pairwise_corr():
    days = _warmup_bdays(30)
    fw = assert_phase1_warmup_label_firewall(days)
    assert fw["max_label_eval_date"] <= WARMUP_CUTOFF_DATE
    assert fw["oof_label_days_touched"] == 0
    assert len(fw["warmup_dates_sha256"]) == 64

    # 任何 >= 2024-07-01 行混入必须立即拦截
    with pytest.raises(WarmupLabelFirewallError):
        assert_phase1_warmup_label_firewall([*days, OOF_FIRST_DATE])

    rng = np.random.default_rng(101)
    n_s = 40
    dates_arr = np.repeat(days, n_s)
    n = len(dates_arr)
    slots_arr = np.full(n, "grid_05")
    t_dec = np.full(n, int(CLOCK_NS[20]), dtype=np.int64)
    base_f = rng.normal(0.0, 1.0, size=n)
    true_a = rng.normal(0.0, 1.0, size=n)
    dup_a = 0.96 * true_a + rng.normal(0.0, 0.25, size=n)  # 强共线副本，|corr| > 0.9
    orth_b = rng.normal(0.0, 1.0, size=n)
    noise_c = rng.normal(0.0, 1.0, size=n)

    e_mid = np.full(n, 20.0)
    b_in = e_mid - 0.01
    a_in = e_mid + 0.01
    cl_by_h = {}
    for h in WAVE3_EVAL_HORIZONS:
        ret_bp = 12.0 * base_f + 18.0 * true_a + (14.0 if h in ("15m", "30m") else 4.0) * orth_b + rng.normal(0.0, 12.0, size=n)
        out_mid = e_mid * (1.0 + ret_bp * 1e-4)
        cl = compute_clean_label(
            dates=dates_arr,
            entry_bid1=b_in,
            entry_ask1=a_in,
            exit_bid1=out_mid - 0.01,
            exit_ask1=out_mid + 0.01,
            slot_keys=slots_arr,
        )
        cl_by_h[h] = cl.residual_bp

    # 故意混入 1 行 OOF 日期 -> 必抛 WarmupLabelFirewallError
    bad_dates = dates_arr.copy()
    bad_dates[-1] = OOF_FIRST_DATE
    with pytest.raises(WarmupLabelFirewallError):
        screen_warmup_orthogonal_factors(
            market="XSHE",
            dates=bad_dates,
            slot_keys=slots_arr,
            feature_available_at_ns=t_dec,
            decision_at_ns=t_dec,
            candidate_factors={"true_a": true_a, "dup_a": dup_a},
            clean_residual_bp_by_horizon=cl_by_h,
            arrival_half_spread_bp=np.full(n, 5.0),
            prior_liquidity_rmb=np.full(n, 1e8),
            base_factors=base_f,
        )

    lock_flags = (true_a + rng.normal(0.0, 0.8, size=n)) > 1.5
    ledger = screen_warmup_orthogonal_factors(
        market="XSHE",
        dates=dates_arr,
        slot_keys=slots_arr,
        feature_available_at_ns=t_dec,
        decision_at_ns=t_dec,
        candidate_factors={"true_a": true_a, "dup_a": dup_a, "orth_b": orth_b, "noise_c": noise_c},
        clean_residual_bp_by_horizon=cl_by_h,
        arrival_half_spread_bp=np.full(n, 5.0),
        prior_liquidity_rmb=np.full(n, 1e8),
        base_factors=base_f,
        f5_lock_flags=lock_flags,
    )
    assert ledger["schema"] == WAVE3_WARMUP_LEDGER_SCHEMA
    assert ledger["oof_label_days_touched"] == 0
    assert ledger["max_label_eval_date"] <= WARMUP_CUTOFF_DATE
    assert ledger["warmup_dates_sha256"] == fw["warmup_dates_sha256"]
    assert set(ledger["horizons"]) == set(WAVE3_EVAL_HORIZONS)
    assert ledger["selected_max_abs_pairwise_corr"] < DEFAULT_CLONE_DROP_ABS_CORR
    # true_a 与 dup_a (|corr|>=0.95 真克隆) 至多保留一个，且记录于 rejected_clones
    assert not ({"true_a", "dup_a"} <= set(ledger["admitted_factors"]))
    assert "orth_b" in ledger["admitted_factors"]
    assert len(ledger["rejected_clones"]) >= 1
    assert len(ledger["rejected_collinear"]) >= 1
    assert_zero_security_codes(ledger)


def test_fold_admission_fn_enforces_purge_maturity_warmup_and_corr_cap():
    cal = _warmup_bdays(40)
    first_k = cal[35]
    purge = 1
    valid_train_days = cal[:34]  # strictly < first_k - 1 trading day

    rng = np.random.default_rng(77)
    n_s = 30
    d_arr = np.repeat(valid_train_days, n_s)
    n = len(d_arr)
    base_rk = rng.normal(0.0, 1.0, size=(n, 2))
    sig1 = rng.normal(0.0, 1.0, size=n)
    sig1_dup = 0.95 * sig1 + rng.normal(0.0, 0.2, size=n)
    sig2 = rng.normal(0.0, 1.0, size=n)
    y = 10.0 * base_rk[:, 0] + 15.0 * sig1 + 12.0 * sig2 + rng.normal(0.0, 10.0, size=n)
    cand = np.column_stack([sig1, sig1_dup, sig2])

    # 1) 正常通过（<= cal[33]）
    res = fold_admission_fn(
        first_day_k=first_k,
        purge_days=purge,
        dates=d_arr,
        maturity_dates=d_arr,
        base_ranks=base_rk,
        cand_ranks=cand,
        cand_names=["sig1", "sig1_dup", "sig2"],
        y_target=y,
        trading_calendar=cal,
        phase1_warmup_only=True,
    )
    assert res["oof_label_days_touched"] == 0
    assert res["max_abs_pairwise_corr"] < DEFAULT_CLONE_DROP_ABS_CORR
    assert "sig2" in res["admitted_names"]
    assert not ({"sig1", "sig1_dup"} <= set(res["admitted_names"]))
    assert len(res["rejected_clones"]) >= 1

    # 2) purge 边界日 cal[34] 必须被拒
    bad_d = d_arr.copy()
    bad_d[-1] = cal[34]
    with pytest.raises(CausalLeakageError, match="purge"):
        fold_admission_fn(
            first_day_k=first_k,
            purge_days=purge,
            dates=bad_d,
            maturity_dates=bad_d,
            base_ranks=base_rk,
            cand_ranks=cand,
            cand_names=["sig1", "sig1_dup", "sig2"],
            y_target=y,
            trading_calendar=cal,
        )

    # 3) 未成熟跨折 F5 样本必须被拒
    bad_m = d_arr.copy()
    bad_m[-1] = first_k
    with pytest.raises(CausalLeakageError, match="未成熟"):
        fold_admission_fn(
            first_day_k=first_k,
            purge_days=purge,
            dates=d_arr,
            maturity_dates=bad_m,
            base_ranks=base_rk,
            cand_ranks=cand,
            cand_names=["sig1", "sig1_dup", "sig2"],
            y_target=y,
            trading_calendar=cal,
        )

    # 4) purge 间隔内的未成熟样本必须被拒（purge=2, effective_max_train_date=cal[32], maturity=cal[33]）
    bad_m_purge = d_arr.copy()
    bad_m_purge[-1] = cal[33]
    with pytest.raises(CausalLeakageError, match="purge"):
        fold_admission_fn(
            first_day_k=first_k,
            purge_days=2,
            dates=np.where(d_arr > cal[32], cal[32], d_arr),
            maturity_dates=bad_m_purge,
            base_ranks=base_rk,
            cand_ranks=cand,
            cand_names=["sig1", "sig1_dup", "sig2"],
            y_target=y,
            trading_calendar=cal,
        )

    # 5) 无显式 trading_calendar 时，跨周末 purge_days=1 仍拦截紧邻周五
    with pytest.raises(CausalLeakageError, match="purge"):
        fold_admission_fn(
            first_day_k="2024-06-03",
            purge_days=1,
            dates=np.array(["2024-05-31"] * 20),
            maturity_dates=np.array(["2024-05-31"] * 20),
            base_ranks=np.zeros((20, 1)),
            cand_ranks=np.zeros((20, 1)),
            cand_names=["a"],
            y_target=np.zeros(20),
        )

    # 6) phase1_warmup_only=True 拦截 OOF 折
    with pytest.raises(WarmupLabelFirewallError):
        fold_admission_fn(
            first_day_k="2024-07-15",
            purge_days=1,
            dates=np.array(["2024-07-02"] * 20),
            maturity_dates=np.array(["2024-07-02"] * 20),
            base_ranks=np.zeros((20, 1)),
            cand_ranks=np.zeros((20, 1)),
            cand_names=["a"],
            y_target=np.zeros(20),
            phase1_warmup_only=True,
        )


def test_four_families_1tick_causal_invariance_and_poison_control():
    inp = _make_synthetic_day_inputs(n_sub=18, seed=99)
    n_sub = len(inp["codes"])
    avail_ns = CLOCK_NS.copy()

    def _predictor(data, cut_ns: int) -> np.ndarray:
        ts = data["available_at_ns"]
        # 用严格 <= cut_ns 的数据重建 240 根矩阵（未知未来槽位留 NaN）
        c = np.full((n_sub, 240), np.nan, dtype=np.float64)
        lo = np.full((n_sub, 240), np.nan, dtype=np.float64)
        hi = np.full((n_sub, 240), np.nan, dtype=np.float64)
        vl = np.zeros((n_sub, 240), dtype=np.float64)
        am = np.zeros((n_sub, 240), dtype=np.float64)
        f5 = np.zeros((3, 240), dtype=np.float64)
        keep_idx = np.flatnonzero(ts <= cut_ns)
        for p_i in keep_idx.tolist():
            m = int(data["minute_idx"][p_i])
            c[:, m] = data["close_mat"][p_i]
            lo[:, m] = data["low_mat"][p_i]
            hi[:, m] = data["high_mat"][p_i]
            vl[:, m] = data["vol_mat"][p_i]
            am[:, m] = data["amt_mat"][p_i]
            if int(data["fut_avail_ns"][p_i]) <= cut_ns:
                f5[:, m] = data["fut_mat"][p_i]
        m_cut = int(np.max(data["minute_idx"][keep_idx]))
        tbl, _ = compute_day_w3_minute_features_arrays(
            **{
                **inp,
                "close_1m": c,
                "low_1m": lo,
                "high_1m": hi,
                "vol_1m": vl,
                "amt_1m": am,
                "fut_ret_5m_bp": f5,
            }
        )
        out = []
        for col in W3_MINUTE_ALL_FEATURE_COLUMNS:
            arr = tbl[col].to_numpy().reshape(n_sub, 240)[:, m_cut]
            out.append(np.nan_to_num(arr, nan=0.0))
        return np.column_stack(out)

    market_data = {
        "available_at_ns": avail_ns,
        "fut_avail_ns": avail_ns + FUTURES_1M_DELIVERY_LAG_NS,
        "minute_idx": np.arange(240, dtype=np.int64),
        "close_mat": inp["close_1m"].T.copy(),
        "low_mat": inp["low_1m"].T.copy(),
        "high_mat": inp["high_1m"].T.copy(),
        "vol_mat": inp["vol_1m"].T.copy(),
        "amt_mat": inp["amt_1m"].T.copy(),
        "fut_mat": inp["fut_ret_5m_bp"].T.copy(),
    }

    for cut_m in (20, 65, 140, 225):  # 09:51, 10:36, 13:21, 14:46
        # 为内置 1-tick 投毒负控额外提供 1 维标量探针列（满足 eval_kernel float(col_vals[earliest_pos]) 契约）
        md_with_probe = {
            **market_data,
            "_probe_scalar": inp["close_1m"][0].copy(),
        }
        res = assert_causal_invariance(
            _predictor,
            md_with_probe,
            int(CLOCK_NS[cut_m]),
            time_col="available_at_ns",
            value_cols=["_probe_scalar", "close_mat", "low_mat", "high_mat", "vol_mat", "amt_mat", "fut_mat"],
            run_builtin_poison_negative_control=True,
        )
        assert res["max_abs_diff_truncation"] == 0.0
        assert res["max_abs_diff_perturbation"] == 0.0
        assert res["poison_1tick_negative_control_caught"] is True


def test_lunch_break_isolation_blocks_all_1301_to_1315_cross_lunch_lookbacks():
    inp_a = _make_synthetic_day_inputs(n_sub=20, seed=123)
    inp_b = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in inp_a.items()}
    # 极端篡改上午 11:15..11:30 价格
    inp_b["close_1m"][:, 104:120] *= 3.5
    inp_b["low_1m"][:, 104:120] *= 3.5
    inp_b["high_1m"][:, 104:120] *= 3.5

    tbl_a, diag_a = compute_day_w3_minute_features_arrays(**inp_a)
    tbl_b, diag_b = compute_day_w3_minute_features_arrays(**inp_b)
    assert diag_a["lunch_non_null_count"] == 0
    assert diag_b["lunch_non_null_count"] == 0

    n_sub = len(inp_a["codes"])
    for col in W3_MINUTE_ALL_FEATURE_COLUMNS:
        va = tbl_a[col].to_numpy().reshape(n_sub, 240)[:, 120:]
        vb = tbl_b[col].to_numpy().reshape(n_sub, 240)[:, 120:]
        # 下午全部 120 分钟必须与上午 11:15..11:30 极端篡改完全零位差（含 NaN 位置）
        np.testing.assert_array_equal(np.isnan(va), np.isnan(vb))
        fin = np.isfinite(va)
        np.testing.assert_array_equal(va[fin], vb[fin])


def test_prior_t_minus_1_zero_leakage_and_beta_h_epps_accuracy():
    rng = np.random.default_rng(2026)
    n_days, n_codes = 25, 10
    fut_1m_bp = rng.normal(0.0, 8.0, size=(n_days, 3, 240))
    pool_idx = np.zeros((n_days, n_codes), dtype=np.int32)  # CSI300 -> IF
    close_1m = np.full((n_days, n_codes, 240), 20.0, dtype=np.float32)

    # 股 0：日频先验 beta_20d = 1.4，但日内 3m 真实 beta = 0.5（模拟 Epps 效应）
    # 股 1：日频先验 beta_20d = 1.0，日内 3m 真实 beta = 1.8
    for d in range(n_days):
        f_lvl = np.ones(240)
        f_lvl[:120] = np.cumprod(1.0 + fut_1m_bp[d, 0, :120] * 1e-4)
        f_lvl[120:] = np.cumprod(1.0 + fut_1m_bp[d, 0, 120:] * 1e-4)
        f_step = fut_1m_bp[d, 0]
        for j in range(n_codes):
            b_true = 0.5 if j == 0 else (1.8 if j == 1 else 1.0)
            s_step = b_true * f_step + rng.normal(0.0, 1.5, size=240)
            p_arr = np.ones(240)
            p_arr[:120] = 20.0 * np.cumprod(1.0 + s_step[:120] * 1e-4)
            p_arr[120:] = 20.0 * np.cumprod(1.0 + s_step[120:] * 1e-4)
            close_1m[d, j] = p_arr.astype(np.float32)

    beta_anchor = np.ones((n_days, n_codes), dtype=np.float32)
    beta_anchor[:, 0] = 1.4
    bh_a = compute_rolling_intraday_horizon_betas(
        close_1m=close_1m, pool_idx=pool_idx, fut_close_1m_bp=fut_1m_bp, beta_20d_mkt=beta_anchor
    )
    # 篡改最后一日 T=-1 的全部行情 -> 第 T=-1 日的 6 期限 beta_h 必须逐位不变！
    close_pert = close_1m.copy()
    close_pert[-1] *= 5.0
    fut_pert = fut_1m_bp.copy()
    fut_pert[-1] += 250.0
    bh_b = compute_rolling_intraday_horizon_betas(
        close_1m=close_pert, pool_idx=pool_idx, fut_close_1m_bp=fut_pert, beta_20d_mkt=beta_anchor
    )
    for col in BETA_H_COLS:
        np.testing.assert_array_equal(bh_a[col][-1], bh_b[col][-1])
        assert np.all(np.isfinite(bh_a[col]))
        assert float(bh_a[col].min()) >= 0.2 and float(bh_a[col].max()) <= 2.5

    assert float(bh_a["beta_h_3m"][-1, 0]) < 0.75
    assert float(bh_a["beta_h_3m"][-1, 1]) > 1.50

    # 概念同伴权重零当日泄漏与确定性
    resid_h = rng.normal(0.0, 1.0, size=(20, 12))
    resid_h[:, 5] = resid_h[:, 0] * 0.9 + rng.normal(0.0, 0.1, size=20)
    ind_c = np.array([i % 3 for i in range(12)], dtype=np.int32)
    ind_c[5] = (ind_c[0] + 1) % 3  # 跨行业强共振
    p_idx, p_w = compute_causal_concept_peer_weights_day(
        resid_h, np.ones((20, 12), dtype=bool), ind_c, np.full(12, 1e8), [f"00{1000+i}" for i in range(12)]
    )
    assert 5 in p_idx[0]
    assert np.isclose(float(p_w[0].sum()), 1.0, atol=1e-5)


def test_dual_market_schema_roundtrip_and_zero_security_codes(tmp_path: Path):
    for market in ("XSHE", "XSHG"):
        tag = market.lower()
        inp = _make_synthetic_day_inputs(n_sub=12, seed=321, market=market)
        d_str = "2024-06-03"
        tbl_m, diag_m = compute_day_w3_minute_features_arrays(**inp)
        assert diag_m["lunch_non_null_count"] == 0
        mf_path = tmp_path / f"minute_features_w3_{tag}" / f"{d_str}.parquet"
        write_parquet_zstd(tbl_m, mf_path, compression_level=3)

        dp_feats = {
            "beta_20d_mkt": np.ones((1, 12), dtype=np.float32),
            **{c: np.ones((1, 12), dtype=np.float32) for c in BETA_H_COLS},
            "overnight_gap_barra_resid_bp": np.zeros((1, 12), dtype=np.float32),
            **{c: np.zeros((1, 12), dtype=np.float32) for c in D130_COMPOSITE_COLS},
        }
        dp_tbl, _ = build_w3_daily_priors_table(
            days=[d_str],
            all_codes=inp["codes"],
            day_active_code_indices=[np.arange(12, dtype=np.int32)],
            feature_matrices=dp_feats,
        )
        dp_path = tmp_path / f"daily_priors_w3_{tag}.parquet"
        write_parquet_zstd(dp_tbl, dp_path, compression_level=3)

        v = _verify_exported_w3_bridge_dir(tmp_path, market, [d_str], [d_str])
        assert v["schema_and_types_matched"] is True
        assert v["lunch_isolation_verified"] is True
        assert v["primary_key_unique_verified"] is True
        assert_zero_security_codes(v)

    # 验证 60m 退出映射不跨午休、不超 14:56
    assert exit_minute_for_horizon_w3(0, "60m") == 60
    assert exit_minute_for_horizon_w3(220, "60m") == 235
    # 验证 Stage0MarketHalfSpreadTable 支持双市分组
    mock_book = {
        "cutoffs": ["09:35", "10:00"],
        "scale": 1_000_000,
        "groups": {
            f"{pref}.{pool}": {
                "columns": ["book.half_spread_bp"],
                "values": [[5.0], [4.0]],
            }
            for pref in ("XSHE.main", "XSHE.chinext", "XSHG.main", "XSHG.star")
            for pool in ("csi300", "csi500", "csi1000", "csi2000", "other")
        },
    }
    for mk in ("XSHE", "XSHG"):
        st = Stage0MarketHalfSpreadTable.from_stage0_book_json(mock_book, market=mk)
        res = st.lookup_minute_vec(np.array([0, 1]), np.array([0, 3]), np.array([4, 30]))
        assert res.shape == (2,) and np.all(res > 0.0)


def test_family4_futures_lag1_buffer_and_partial_overlap_peer_corr():
    inp = _make_synthetic_day_inputs(n_sub=12, seed=404, market="XSHG")
    inp["fut_ret_5m_bp"] = np.full((3, 240), 25.0, dtype=np.float64)
    tbl_a, diag_a = compute_day_w3_minute_features_arrays(**inp)
    assert diag_a["lunch_non_null_count"] == 0
    n_sub = len(inp["codes"])
    for f_col in ("w3_f4_mkt_crash_beta_overshoot_5m_bp", "w3_f4_limit_squeeze_vol_hazard"):
        mat = tbl_a[f_col].to_numpy().reshape(n_sub, 240)
        assert not np.any(np.isfinite(mat[:, :6]))
        assert not np.any(np.isfinite(mat[:, 120:126]))
        assert np.any(np.isfinite(mat[:, 20]))

    # 篡改分钟 20 的期指收益 -> 行 20 必须逐位不变；篡改分钟 19 -> 行 20 必须改变
    inp_same = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in inp.items()}
    inp_same["fut_ret_5m_bp"][:, 20] = -180.0
    tbl_same, _ = compute_day_w3_minute_features_arrays(**inp_same)

    inp_lag = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in inp.items()}
    inp_lag["fut_ret_5m_bp"][:, 19] = -180.0
    tbl_lag, _ = compute_day_w3_minute_features_arrays(**inp_lag)

    for f_col in ("w3_f4_mkt_crash_beta_overshoot_5m_bp", "w3_f4_limit_squeeze_vol_hazard"):
        va = tbl_a[f_col].to_numpy().reshape(n_sub, 240)[:, 20]
        vs = tbl_same[f_col].to_numpy().reshape(n_sub, 240)[:, 20]
        vl = tbl_lag[f_col].to_numpy().reshape(n_sub, 240)[:, 20]
        np.testing.assert_array_equal(va, vs)
        assert not np.allclose(va, vl, equal_nan=True)

    # 停牌局部缺失场景下 pairwise 共同有效日相关系数必须严格匹配 scipy/numpy 精确相关
    w_len, nc = 20, 6
    rng = np.random.default_rng(515)
    r_mat = rng.normal(0.0, 1.0, size=(w_len, nc))
    r_mat[:, 3] = 0.92 * r_mat[:, 0] + rng.normal(0.0, 0.1, size=w_len)
    ok_mat = np.ones((w_len, nc), dtype=bool)
    ok_mat[:4, 3] = False
    r_mat[:4, 0] = 50.0  # 股 3 停牌期间股 0 极端跳跃，不得稀释两者共同有效日相关性
    ind_c = np.array([0, 0, 1, 1, 2, 2], dtype=np.int32)
    p_idx, p_w = compute_causal_concept_peer_weights_day(
        r_mat, ok_mat, ind_c, np.full(nc, 1e8), [f"60{1000+i}" for i in range(nc)]
    )
    assert 3 in p_idx[0]
    assert np.isclose(float(p_w[0].sum()), 1.0, atol=1e-5)


def test_load_wangly_130col_multi_year_merge_and_industry_name_join(tmp_path: Path):
    import pyarrow as pa
    from research.t0_eval_fixture.wave3_bridge_exporter import load_wangly_130col_priors
    from research.t0_eval_fixture.dev_catalog import file_sha256

    days = [f"2024-06-{d:02d}" for d in (17, 18, 19, 20, 21, 24, 25)] + ["2025-01-02", "2025-01-03"]
    codes = ["600001", "600002", "600003", "600004"]

    def _save_slice(name: str, tbl: pa.Table, scope: str, cols: list[str], vids: list[str]):
        p = tmp_path / name
        sz, sha = write_parquet_zstd(tbl, p, compression_level=1)
        return {"relative_path": name, "sha256": sha, "bytes": sz, "scope": scope, "columns": cols, "variants": vids}

    # 2024 + 2025 两个 stock 分片 + 2024/2025 market 分片 + industry 中文行业名分片
    rows_s24 = [(d, c, float(i + j * 10)) for i, d in enumerate(days[:7]) for j, c in enumerate(codes)]
    rows_s25 = [(d, c, float(100 + i + j * 10)) for i, d in enumerate(days[7:]) for j, c in enumerate(codes)]
    s24 = _save_slice(
        "s00_stock.parquet",
        pa.table({"date": [r[0] for r in rows_s24], "code": [r[1] for r in rows_s24], "stk_sse": [r[2] for r in rows_s24]}),
        "stock", ["stk_sse"], ["V-STK"],
    )
    s25 = _save_slice(
        "s01_stock.parquet",
        pa.table({"date": [r[0] for r in rows_s25], "code": [r[1] for r in rows_s25], "stk_sse": [r[2] for r in rows_s25]}),
        "stock", ["stk_sse"], ["V-STK"],
    )
    m24 = _save_slice(
        "s02_market.parquet",
        pa.table({"date": days[:7], "mkt_shared": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0]}),
        "market", ["mkt_shared"], ["V-MKT"],
    )
    m25 = _save_slice(
        "s03_market.parquet",
        pa.table({"date": days[7:], "mkt_shared": [8.0, 9.0]}),
        "market", ["mkt_shared"], ["V-MKT"],
    )
    i_rows = [(d, nm, float(k + 1)) for d in days for k, nm in enumerate(("银行", "计算机"))]
    i_sl = _save_slice(
        "s04_industry.parquet",
        pa.table({"date": [r[0] for r in i_rows], "industry": [r[1] for r in i_rows], "ind_shared": [r[2] for r in i_rows]}),
        "industry", ["ind_shared"], ["V-IND"],
    )
    manifest = {
        "variant_count": 3,
        "wenjie_unavailable_count": 0,
        "sealed_root": str(tmp_path),
        "slices": {"s00": s24, "s01": s25, "s02": m24, "s03": m25, "s04": i_sl},
        "variants": {
            "V-STK": {"family_id": "FAM-ACTIVITY-ATTENTION-001", "scope": "stock", "type": "continuous", "alias": "stk_sse", "fallback_col": "stk_szse", "slice_keys": ["s00", "s01"]},
            "V-MKT": {"family_id": "FAM-BREADTH-CONSTRAINT-001", "scope": "market", "type": "continuous", "alias": "mkt_shared", "fallback_col": "mkt_shared", "slice_keys": ["s02", "s03"]},
            "V-IND": {"family_id": "FAM-LIQCOMMON-INDUSTRY-002", "scope": "industry", "type": "continuous", "alias": "ind_shared", "fallback_col": "ind_shared", "slice_keys": ["s04"]},
        },
    }
    ind_code_by_day = {d: {codes[0]: "801780.INDX", codes[1]: "801780.INDX", codes[2]: "801750.INDX", codes[3]: "801750.INDX"} for d in days}
    ind_name_by_day = {d: {codes[0]: "银行", codes[1]: "银行", codes[2]: "计算机", codes[3]: "计算机"} for d in days}
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    comps, _, diag = load_wangly_130col_priors(
        market="XSHG",
        days=days,
        all_codes=codes,
        ind_by_day=ind_code_by_day,
        ind_name_by_day=ind_name_by_day,
        stock_vol_daily_bp=np.linspace(100.0, 200.0, len(days) * len(codes)).reshape(len(days), len(codes)),
        beta_20d_mat=np.ones((len(days), len(codes)), dtype=np.float32),
        d130_manifest=manifest,
        catalog=cat,
    )
    assert diag["loaded_continuous_variants"] == 3
    # 2024 年第 0 天与 2025 年最后一天必须同时非空（无分片覆写）
    stk_mat = comps["w3_d130_activity_attention_grain_t1"]
    assert np.all(np.isfinite(stk_mat[0])) and np.all(np.isfinite(stk_mat[-1]))
    # market 跨年扩窗 z-score 不得在 2025-01-02 重置为 NaN
    mkt_mat = comps["w3_d130_mkt_stress_x_stock_vol_0935"]
    assert np.all(np.isfinite(mkt_mat[-2:])) and not np.any(np.isfinite(mkt_mat[:5]))
    # industry 必须按中文名匹配达 100% 覆盖
    ind_mat = comps["w3_d130_ind_liqcommon_0935"]
    assert np.all(np.isfinite(ind_mat))
    assert diag["composite_coverage"]["w3_d130_ind_liqcommon_0935"] == 1.0


def test_p9_clone_drop_and_orthogonal_residual_and_hazard_rescue():
    days = _warmup_bdays(35)
    rng = np.random.default_rng(20261224)
    n_s = 60
    dates_arr = np.repeat(days, n_s)
    n = len(dates_arr)
    slots_arr = np.full(n, "grid_05")
    t_dec = np.full(n, int(CLOCK_NS[20]), dtype=np.int64)

    base_f = rng.normal(0.0, 1.0, size=n)
    anchor_a = rng.normal(0.0, 1.0, size=n)
    indep_alpha = rng.normal(0.0, 1.0, size=n)
    raw_clone_e = rng.normal(0.0, 1.0, size=n)
    raw_noise = rng.normal(0.0, 1.0, size=n)

    e_mid = np.full(n, 20.0)
    cl_by_h = {}
    for h in WAVE3_EVAL_HORIZONS:
        alpha_bp = 10.0 * base_f + 25.0 * anchor_a + 6.0 * indep_alpha
        ret_bp = alpha_bp + rng.normal(0.0, 20.0, size=n)
        out_mid = e_mid * (1.0 + ret_bp * 1e-4)
        cl = compute_clean_label(
            dates=dates_arr,
            entry_bid1=e_mid - 0.01,
            entry_ask1=e_mid + 0.01,
            exit_bid1=out_mid - 0.01,
            exit_ask1=out_mid + 0.01,
            slot_keys=slots_arr,
        )
        cl_by_h[h] = cl.residual_bp

    # 构造严格正交于全部标签与基座的真克隆噪声与无增量噪声，保证测试夹具精确满足原假设前提
    e_clone = np.empty_like(raw_clone_e)
    pure_noise = np.empty_like(raw_noise)
    y_mat = np.column_stack([cl_by_h[h] for h in WAVE3_EVAL_HORIZONS])
    for di in range(len(days)):
        sl = slice(di * n_s, (di + 1) * n_s)
        basis_c = np.column_stack([np.ones(n_s), base_f[sl], anchor_a[sl], indep_alpha[sl]])
        coef_c, *_ = np.linalg.lstsq(basis_c, raw_clone_e[sl], rcond=None)
        e_clone[sl] = raw_clone_e[sl] - basis_c @ coef_c
        e_clone[sl] /= max(float(np.std(e_clone[sl])), 1e-6)
        basis_n = np.column_stack([basis_c, y_mat[sl]])
        coef_n, *_ = np.linalg.lstsq(basis_n, raw_noise[sl], rcond=None)
        pure_noise[sl] = raw_noise[sl] - basis_n @ coef_n
        pure_noise[sl] /= max(float(np.std(pure_noise[sl])), 1e-6)

    clone_a = 0.965 * anchor_a + 0.25 * e_clone                     # |corr| ~ 0.968 >= 0.95 真克隆
    resid_rescue_b = 0.85 * anchor_a + 0.52 * indep_alpha            # |corr| ~ 0.85, 残差强 alpha
    noisy_copy_c = 0.84 * anchor_a + 0.54 * pure_noise               # |corr| ~ 0.84, 无残差增量
    hazard_driver = rng.normal(0.0, 1.0, size=n)
    hazard_rescue_d = 0.80 * anchor_a + 0.60 * hazard_driver         # |corr| ~ 0.80, 无残差 alpha 但强 lock_hazard 增量

    # 涨跌停锁死标志由 hazard_driver 主导，与 anchor_a/indep_alpha/pure_noise 无关
    lock_flags = (hazard_driver + rng.normal(0.0, 0.35, size=n)) > 1.35

    ledger = screen_warmup_orthogonal_factors(
        market="XSHE",
        dates=dates_arr,
        slot_keys=slots_arr,
        feature_available_at_ns=t_dec,
        decision_at_ns=t_dec,
        candidate_factors={
            "anchor_a": anchor_a,
            "clone_a": clone_a,
            "resid_rescue_b": resid_rescue_b,
            "noisy_copy_c": noisy_copy_c,
            "hazard_rescue_d": hazard_rescue_d,
        },
        clean_residual_bp_by_horizon=cl_by_h,
        arrival_half_spread_bp=np.full(n, 5.0),
        prior_liquidity_rmb=np.full(n, 1e8),
        base_factors=base_f,
        f5_lock_flags=lock_flags,
    )
    admitted = set(ledger["admitted_factors"])
    clone_names = {r["factor_name"] for r in ledger["rejected_clones"]}
    band_rej_names = {r["factor_name"] for r in ledger["rejected_band_no_increment"]}
    pair_meta = {r["candidate_factor"]: r for r in ledger["correlated_pair_metadata"]}

    assert ledger["schema"] == WAVE3_WARMUP_LEDGER_SCHEMA
    assert ledger["selected_max_abs_pairwise_corr"] < 0.95
    assert "anchor_a" in admitted
    assert "clone_a" in clone_names and "clone_a" not in admitted
    assert "resid_rescue_b" in admitted
    assert "noisy_copy_c" in band_rej_names and "noisy_copy_c" not in admitted
    assert "hazard_rescue_d" in admitted

    assert "resid_rescue_b" in pair_meta
    assert pair_meta["resid_rescue_b"]["admission_mode"] in ("orthogonal_residual_rescue", "residual_and_hazard_rescue")
    assert abs(pair_meta["resid_rescue_b"]["residual_orth_rank_ic_t"]) >= 2.0
    assert pair_meta["resid_rescue_b"]["residual_fdr_q_value"] <= 0.05
    assert abs(pair_meta["resid_rescue_b"]["ols_beta_mean"] - 0.85) < 0.12
    assert "suggested_spread_descriptor" in pair_meta["resid_rescue_b"]
    # 确保公式字串中斜率不会产生 6 位连续数字触发零证券代码校验
    assert_zero_security_codes({"formula": f"a - ({0.612345:.4f}) * b"})

    assert "hazard_rescue_d" in pair_meta
    assert pair_meta["hazard_rescue_d"]["admission_mode"] in ("hazard_incremental_rescue", "residual_and_hazard_rescue")
    assert pair_meta["hazard_rescue_d"]["delta_lock_hazard_auc"] >= 0.005
    assert (
        pair_meta["hazard_rescue_d"]["cand_lock_top_decile_lift"] >= 2.0
        or pair_meta["hazard_rescue_d"]["cand_lock_hazard_auc"] >= 0.65
    )
    assert_zero_security_codes(ledger)

    # 同步验证 fold_admission_fn P9 残差救回路径
    cal = _warmup_bdays(40)
    fold_res = fold_admission_fn(
        first_day_k=cal[36],
        purge_days=1,
        dates=dates_arr,
        maturity_dates=dates_arr,
        base_ranks=base_f[:, None],
        cand_ranks=np.column_stack([anchor_a, clone_a, resid_rescue_b, noisy_copy_c]),
        cand_names=["anchor_a", "clone_a", "resid_rescue_b", "noisy_copy_c"],
        y_target=cl_by_h["15m"],
        trading_calendar=cal,
        phase1_warmup_only=True,
    )
    assert "resid_rescue_b" in fold_res["admitted_names"]
    assert "clone_a" in {r["factor_name"] for r in fold_res["rejected_clones"]}
    assert "noisy_copy_c" in {r["factor_name"] for r in fold_res["rejected_band_no_increment"]}
    assert fold_res["max_abs_pairwise_corr"] < 0.95


def test_opus_a1_column_unlock_gate_masks_0931_0935_and_catches_future_injection():
    # 09:29:59, 09:31:00, 09:35:00, 09:35:05, 09:40:00
    dec_ns = np.array(
        [34_199_000_000_000, 34_260_000_000_000, 34_500_000_000_000, 34_505_000_000_000, 34_800_000_000_000],
        dtype=np.int64,
    )
    feats = {
        # 纯 T-1 (0)
        "beta_20d_mkt": np.ones(5),
        "beta_h_5m": np.ones(5),
        "overnight_gap_barra_resid_bp": np.full(5, 12.0),
        "w3_d130_prev_closeauc_conc_t1": np.full(5, 0.2),
        "w3_raw130_var_float_supply_001_01": np.full(5, 0.3),
        # 纯 09:25 竞价 (34_200_000_000_000)
        "w3_raw130_var_auction_imbalance_001_06": np.full(5, 0.1),
        "w3_raw130_var_auction_revision_001_02": np.full(5, -0.1),
        # 依赖 09:30-09:35 / 09:35 确认状态 (34_505_000_000_000)
        "w3_d130_regime_reopen_age_t1": np.full(5, 0.4),
        "w3_d130_tplusone_gainmass_0935": np.full(5, -0.2),
        "w3_d130_ind_liqcommon_0935": np.full(5, 0.15),
        "w3_d130_auction_imb_rev_0925": np.full(5, 0.05),
        "w3_raw130_var_tplusone_gainmass_001_05": np.full(5, -0.25),
        "w3_raw130_var_auction_imbalance_001_04": np.full(5, 0.12),
    }
    # 确认关键时钟映射符合一手 YAML
    assert column_unlock_ns_map["beta_20d_mkt"] == UNLOCK_NS_PREV_DAY
    assert column_unlock_ns_map["w3_raw130_var_auction_imbalance_001_06"] == UNLOCK_NS_AUCTION_0925
    assert column_unlock_ns_map["w3_d130_auction_imb_rev_0925"] == UNLOCK_NS_OPEN5M_0935_PLUS5S
    assert column_unlock_ns_map["w3_raw130_var_auction_imbalance_001_04"] == UNLOCK_NS_OPEN5M_0935_PLUS5S
    assert column_unlock_ns_map["w3_d130_regime_reopen_age_t1"] == UNLOCK_NS_OPEN5M_0935_PLUS5S

    gated, audit = apply_wave3_feature_availability_gate(feats, dec_ns, decision_mode="grid")
    # 纯函数不得篡改输入数组
    assert np.all(np.isfinite(feats["w3_d130_tplusone_gainmass_0935"]))

    # 纯 T-1 列全部 5 个时点均可见
    for col in (
        "beta_20d_mkt", "beta_h_5m", "overnight_gap_barra_resid_bp",
        "w3_d130_prev_closeauc_conc_t1", "w3_raw130_var_float_supply_001_01",
    ):
        assert np.all(np.isfinite(gated[col]))

    # 纯 09:25 竞价列在 09:29:59 遮蔽，在 09:31:00..09:40:00 可见
    for col in ("w3_raw130_var_auction_imbalance_001_06", "w3_raw130_var_auction_revision_001_02"):
        assert np.isnan(gated[col][0])
        assert np.all(np.isfinite(gated[col][1:]))

    # 09:35:05 列在 09:29:59、09:31:00、09:35:00 三刻全部硬置 NaN，仅 09:35:05 与 09:40:00 可见
    for col in (
        "w3_d130_regime_reopen_age_t1", "w3_d130_tplusone_gainmass_0935",
        "w3_d130_ind_liqcommon_0935", "w3_d130_auction_imb_rev_0925",
        "w3_raw130_var_tplusone_gainmass_001_05", "w3_raw130_var_auction_imbalance_001_04",
    ):
        assert np.all(np.isnan(gated[col][:3]))
        assert np.all(np.isfinite(gated[col][3:]))
        assert audit["per_column_masked_count"][col] == 3

    # 分钟网格对齐：09:40:00 下 bar_end_ns=34_800e9, fut_avail_ns=34_805e9 必须通过（fut_avail_ns - 60s <= dec）
    g_ns = np.array([34_800_000_000_000], dtype=np.int64)
    min_feats = {
        "w3_f1_ind_megacap_to_small_spillover_5m_loo_bp": np.array([3.5]),
        "w3_f4_limit_squeeze_vol_hazard": np.array([1.2]),
    }
    mg, ma = apply_wave3_feature_availability_gate(
        min_feats,
        g_ns,
        minute_bar_end_ns=g_ns,
        minute_fut_avail_ns=g_ns + 5_000_000_000,
        decision_mode="grid",
    )
    assert ma["minute_alignment_verified"] is True and ma["futures_lag1_verified"] is True
    assert np.isfinite(mg["w3_f4_limit_squeeze_vol_hazard"][0])

    # 唤醒对齐：09:40:27 必须选中 09:40:00 bar
    bar_axis = np.array([34_740_000_000_000, 34_800_000_000_000, 34_860_000_000_000], dtype=np.int64)
    w_aligned, wb, wf, wa = align_wave3_minute_features_to_decisions(
        bar_end_ns=bar_axis,
        fut_avail_ns=bar_axis + 5_000_000_000,
        minute_features={
            "w3_f1_ind_megacap_to_small_spillover_5m_loo_bp": np.array([1.0, 2.0, 3.0]),
            "w3_f4_limit_squeeze_vol_hazard": np.array([0.1, 0.2, 0.3]),
        },
        decision_at_ns=np.array([34_827_000_000_000], dtype=np.int64),
        decision_mode="wakeup",
    )
    assert int(wb[0]) == 34_800_000_000_000
    assert int(wf[0]) == 34_805_000_000_000
    assert w_aligned["w3_f1_ind_megacap_to_small_spillover_5m_loo_bp"][0] == 2.0
    assert wa["futures_lag1_verified"] is True

    # 反例投毒 1：显式注入未来 feature_available_at_ns 必报错
    with pytest.raises(CausalLeakageError):
        apply_wave3_feature_availability_gate(
            {"beta_20d_mkt": np.array([1.0])},
            np.array([34_260_000_000_000], dtype=np.int64),
            feature_available_at_ns={"beta_20d_mkt": np.array([34_261_000_000_000], dtype=np.int64)},
        )

    # 反例投毒 2：未登记列在 strict_unknown_columns=True 下必报错
    with pytest.raises(CausalLeakageError):
        apply_wave3_feature_availability_gate(
            {"w3_unregistered_future_col": np.array([1.0])},
            np.array([34_800_000_000_000], dtype=np.int64),
            strict_unknown_columns=True,
        )

    # 反例投毒 3：assert_pre_masked=True 时 09:35:00 未遮蔽必报错
    with pytest.raises(CausalLeakageError):
        apply_wave3_feature_availability_gate(
            {"w3_d130_tplusone_gainmass_0935": np.array([0.5])},
            np.array([34_500_000_000_000], dtype=np.int64),
            assert_pre_masked=True,
        )

    # 反例投毒 4：网格行 bar_end_ns > decision_at_ns 或错位必报错
    with pytest.raises(CausalLeakageError):
        apply_wave3_feature_availability_gate(
            min_feats,
            np.array([34_800_000_000_000], dtype=np.int64),
            minute_bar_end_ns=np.array([34_860_000_000_000], dtype=np.int64),
            minute_fut_avail_ns=np.array([34_865_000_000_000], dtype=np.int64),
            decision_mode="grid",
        )

    # 反例投毒 5：唤醒行 bar_end_ns > decision_at_ns 必报错
    with pytest.raises(CausalLeakageError):
        apply_wave3_feature_availability_gate(
            min_feats,
            np.array([34_800_000_000_000], dtype=np.int64),
            minute_bar_end_ns=np.array([34_801_000_000_000], dtype=np.int64),
            minute_fut_avail_ns=np.array([34_806_000_000_000], dtype=np.int64),
            decision_mode="wakeup",
        )

    # 反例投毒 6：期指派生项 fut_avail_ns - 60s > decision_at_ns 必报错
    with pytest.raises(CausalLeakageError):
        apply_wave3_feature_availability_gate(
            {"w3_f4_limit_squeeze_vol_hazard": np.array([1.0])},
            np.array([34_800_000_000_000], dtype=np.int64),
            minute_bar_end_ns=np.array([34_800_000_000_000], dtype=np.int64),
            minute_fut_avail_ns=np.array([34_800_000_000_000 + FUTURES_LAG1_OFFSET_NS + 1], dtype=np.int64),
            decision_mode="grid",
        )


def test_raw130_sidecar_roundtrip_truncation_invariance_and_unlock_manifest(tmp_path: Path):
    import pyarrow as pa

    days_5 = ["2024-06-24", "2024-06-25", "2024-06-26", "2024-07-01", "2024-07-02"]
    days_3 = days_5[:3]
    codes = ["000001", "000002", "000003", "000004"]
    # 股 000004 在前 3 天停牌，后 2 天复牌；检验 active_mask_2d 确保截断前后前 3 天逐位一致
    act_5 = np.ones((5, 4), dtype=bool)
    act_5[:3, 3] = False

    rows = []
    for di, d in enumerate(days_5):
        for j, c in enumerate(codes):
            rows.append((d, c, float(di * 10 + j + 1)))
    sl_p = tmp_path / "s00_stock.parquet"
    sz, sha = write_parquet_zstd(
        pa.table({
            "date": [r[0] for r in rows],
            "code": [r[1] for r in rows],
            "col_float": [r[2] for r in rows],
        }),
        sl_p,
        compression_level=1,
    )
    manifest = {
        "variant_count": 1,
        "wenjie_unavailable_count": 0,
        "sealed_root": str(tmp_path),
        "slices": {
            "s00": {
                "relative_path": "s00_stock.parquet",
                "sha256": sha,
                "bytes": sz,
                "scope": "stock",
                "columns": ["col_float"],
                "variants": ["VAR-FLOAT-SUPPLY-001-01"],
            }
        },
        "variants": {
            "VAR-FLOAT-SUPPLY-001-01": {
                "family_id": "FAM-FLOAT-SUPPLY-001",
                "scope": "stock",
                "type": "continuous",
                "alias": "col_float",
                "fallback_col": "col_float",
                "slice_keys": ["s00"],
            }
        },
    }
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    _, raw_5, _ = load_wangly_130col_priors(
        market="XSHE",
        days=days_5,
        all_codes=codes,
        ind_by_day={},
        stock_vol_daily_bp=np.full((5, 4), 150.0, dtype=np.float32),
        beta_20d_mat=np.ones((5, 4), dtype=np.float32),
        d130_manifest=manifest,
        catalog=cat,
        return_stock_raw_variants=True,
        active_mask_2d=act_5,
        selected_stock_vids={"VAR-FLOAT-SUPPLY-001-01"},
        load_market_and_industry=False,
    )
    _, raw_3, _ = load_wangly_130col_priors(
        market="XSHE",
        days=days_3,
        all_codes=codes,
        ind_by_day={},
        stock_vol_daily_bp=np.full((3, 4), 150.0, dtype=np.float32),
        beta_20d_mat=np.ones((3, 4), dtype=np.float32),
        d130_manifest=manifest,
        catalog=cat,
        return_stock_raw_variants=True,
        active_mask_2d=act_5[:3],
        selected_stock_vids={"VAR-FLOAT-SUPPLY-001-01"},
        load_market_and_industry=False,
    )
    np.testing.assert_array_equal(
        raw_5["VAR-FLOAT-SUPPLY-001-01"][:3],
        raw_3["VAR-FLOAT-SUPPLY-001-01"],
    )
    assert np.all(np.isnan(raw_5["VAR-FLOAT-SUPPLY-001-01"][:3, 3]))
    assert np.all(np.isfinite(raw_5["VAR-FLOAT-SUPPLY-001-01"][3:, 3]))

    # 写出 sidecar 与 daily_priors 并验证主键 100% 对齐
    out_dir = tmp_path / "pub"
    rec_dir = tmp_path / "rec"
    day_act_idx = [np.flatnonzero(act_5[di]).astype(np.int32) for di in range(5)]
    sc_col = "w3_raw130_var_float_supply_001_01"
    sc_tbl, sc_diag = build_w3_daily_raw130_table(
        days=days_5,
        all_codes=codes,
        day_active_code_indices=day_act_idx,
        raw130_matrices={sc_col: raw_5["VAR-FLOAT-SUPPLY-001-01"]},
        selected_raw130_cols=[sc_col],
    )
    sc_bytes, sc_sha = write_parquet_zstd(sc_tbl, out_dir / "daily_raw130_w3_xshe.parquet", compression_level=1)
    dp_feats = {
        "beta_20d_mkt": np.ones((5, 4), dtype=np.float32),
        **{c: np.ones((5, 4), dtype=np.float32) for c in BETA_H_COLS},
        "overnight_gap_barra_resid_bp": np.zeros((5, 4), dtype=np.float32),
        **{c: np.zeros((5, 4), dtype=np.float32) for c in D130_COMPOSITE_COLS},
    }
    dp_tbl, _ = build_w3_daily_priors_table(
        days=days_5, all_codes=codes, day_active_code_indices=day_act_idx, feature_matrices=dp_feats
    )
    dp_path = out_dir / "daily_priors_w3_xshe.parquet"
    write_parquet_zstd(dp_tbl, dp_path, compression_level=1)

    v_sc = _verify_exported_w3_raw130_sidecar(
        out_dir, "XSHE", days_5, [sc_col], v1_daily_priors_path=dp_path
    )
    assert v_sc["v1_daily_priors_key_parity_verified"] is True
    assert v_sc["rows_verified"] == 17  # 3*3 + 2*4

    # 解锁清单在缺失列时必 fail-closed，100% 覆盖时通过
    s_sum = {
        "daily_raw130": {
            "relative_path": "daily_raw130_w3_xshe.parquet",
            "sha256": sc_sha,
            "bytes": sc_bytes,
            "rows": sc_diag["rows"],
            "feature_columns": [sc_col],
        }
    }
    with pytest.raises(RuntimeError, match="未全部落盘"):
        write_wave3_column_unlock_manifest(
            out_dir=out_dir,
            receipt_dir=rec_dir,
            ledgers_by_market={"XSHE": {"admitted_factors": [sc_col, "w3_missing_col"]}},
            sidecar_summaries_by_market={"XSHE": s_sum},
            git_revision="testsha",
        )
    man = write_wave3_column_unlock_manifest(
        out_dir=out_dir,
        receipt_dir=rec_dir,
        ledgers_by_market={
            "XSHE": {
                "admitted_factors": [
                    sc_col,
                    "w3_d130_tplusone_gainmass_0935",
                    "w3_f1_concept_corr_cluster_spillover_5m_loo_bp",
                ]
            }
        },
        sidecar_summaries_by_market={"XSHE": s_sum},
        git_revision="testsha",
    )
    assert man["markets"]["XSHE"]["coverage_ratio"] == 1.0
    assert (out_dir / "column_unlock_manifest.json").is_file()
    assert not (out_dir / "_SUCCESS").exists()
    assert not (out_dir / "TRANSFER_MANIFEST.json").exists()
    assert_zero_security_codes(man)
