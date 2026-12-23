"""波次 2 轨道 C 净化特征跨机桥接导出器双端单元测试（Windows + wangly Linux）。

覆盖验收硬门禁：
1. 瑕疵 C1：`k_top == 1` 唯一龙头股自身严格置 `np.nan`；`k_top >= 2` 严格执行留一 LOO；
2. 瑕疵 C2：涨幅并列打破平局严格按 `(-cum_prev, -prior_amount, code)` 且与原始数组排布顺序 0-ULP 无关；
3. 瑕疵 C2：`minute_idx in {0, 1, 2, 120, 121, 122}`（含午后 13:01..13:03 跨午休窗）一律硬置 `np.nan`；
4. 严格 `<= T-1`：`trait20d` 环形缓冲与 `beta_20d_mkt` 滚动 OLS Beta 零当日混入、满 10 日截断 `[0.2, 2.5]` 否则回退 `1.0`；
5. 精细因果解锁（U5-③）与 `+5s` 期指时间对齐、精确 Schema/dtype、`max_date <= '2025-09-30'` 回读验真；
6. 冻结文件 SHA-256 不变、AST 零裸读 Parquet 为空、零证券代码元数据清单断言。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    CatalogBoundaryError,
    DevSealedCatalog,
    assert_zero_security_codes,
    scan_ast_raw_parquet_violations,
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
    compute_sector_top10pct_leader_lead_3m_loo,
)
from research.t0_eval_fixture.wave2_c_bridge_exporter import (
    BRIDGE_CONTRACT_SCHEMA,
    DAILY_PRIOR_ALL_COLUMNS,
    DAILY_PRIOR_FEATURE_COLUMNS,
    MINUTE_ALL_COLUMNS,
    MINUTE_FUTURES_FEATURE_COLUMNS,
    MINUTE_STOCK_FEATURE_COLUMNS,
    build_daily_priors_table,
    compute_day_minute_features_arrays,
    compute_overnight_gap_barra_resid_day,
    compute_rolling_beta_20d_mkt,
    compute_trait20d_and_surprise_from_daily_q,
    compute_xshe_mkt_daily_return,
    load_and_validate_bridge_contract,
    verify_exported_bridge_dir,
    write_parquet_zstd,
)


def _mock_bridge_contract() -> dict[str, Any]:
    return {
        "schema": BRIDGE_CONTRACT_SCHEMA,
        "max_date": DEV_MAX_DATE,
        "expected_days": 425,
        "market": "XSHE",
        "boards": ["00", "300"],
        "frozen_eval_kernel_sha256": FROZEN_EVAL_KERNEL_SHA256,
        "frozen_dev_catalog_sha256": FROZEN_DEV_CATALOG_SHA256,
        "daily_priors_table": {
            "relative_path": "daily_priors.parquet",
            "primary_key": ["date", "code"],
            "columns_by_unlock_clock_ns": {
                "le_prev_day_0ns": [
                    "trait20d_szse344_quantile_mean",
                    "g2_28col_prev_closeauc_resid_prior",
                    "beta_20d_mkt",
                ],
                "ge_092503_33903000000000ns": [
                    "g2_28col_auction_imbalance_orth_prior",
                    "g2_28col_auction_revision_2seg_prior",
                ],
                "ge_093100_34260000000000ns": [
                    "overnight_gap_barra_resid_bp",
                ],
                "ge_093500_34500000000000ns": [
                    "g2_28col_tplusone_gainmass_overhang",
                    "szse344_dir_taker_sweep_minus_maker_prior",
                    "szse344_dir_cancel_phase_impact_prior",
                    "surprise_szse344_vs_trait20d",
                    "morning_szse344_prior_score_raw",
                ],
            },
        },
        "minute_features_table": {
            "relative_dir": "minute_features",
            "file_pattern": "<YYYY-MM-DD>.parquet",
            "primary_key": ["code", "minute_idx"],
            "stock_bar_columns_float32": list(MINUTE_STOCK_FEATURE_COLUMNS),
            "futures_lagged_columns_float32": list(MINUTE_FUTURES_FEATURE_COLUMNS),
        },
    }


def test_frozen_sha256_and_ast_zero_raw_parquet_gate(tmp_path: Path) -> None:
    ids = assert_frozen_identities(enforce_book_sha=False)
    assert ids["eval_kernel_sha256"] == FROZEN_EVAL_KERNEL_SHA256
    assert ids["dev_catalog_sha256"] == FROZEN_DEV_CATALOG_SHA256
    assert ids["wave_spec_schema_sha256"] == FROZEN_WAVE_SPEC_SCHEMA_SHA256

    pkg_root = Path(__file__).resolve().parents[1]
    assert scan_ast_raw_parquet_violations(pkg_root) == []

    # 同步核验导出 CLI 脚本也不含任何裸 Parquet 读调用
    cli_path = pkg_root.parents[1] / "scripts" / "export_wave2_c_bridge.py"
    from research.t0_eval_fixture.dev_catalog import scan_source_for_raw_parquet_violations
    assert scan_source_for_raw_parquet_violations(cli_path.read_text(encoding="utf-8"), rel_path="scripts/export_wave2_c_bridge.py") == []

    # 校验契约加载器
    c_path = tmp_path / "contract.json"
    c_path.write_text(json.dumps(_mock_bridge_contract()), encoding="utf-8")
    loaded = load_and_validate_bridge_contract(c_path)
    assert loaded["max_date"] == DEV_MAX_DATE


def test_fix_c1_singleton_leader_strictly_nan_and_multi_leader_loo() -> None:
    # 行业 0 有 6 只股 -> k_top = ceil(0.6) = 1（唯一龙头）
    # 行业 1 有 15 只股 -> k_top = ceil(1.5) = 2（双龙头 LOO）
    n0, n1 = 6, 15
    n = n0 + n1
    codes = [f"00{1000 + i:04d}" for i in range(n)]
    ind_codes = np.array([0] * n0 + [1] * n1, dtype=np.int32)
    prior_amt = np.linspace(1e7, 5e7, n)

    cum_prev = np.zeros(n, dtype=np.float64)
    r3_now = np.zeros(n, dtype=np.float64)

    # 行业 0：stock 2 为唯一龙头 (cum_prev=500bp, r3_now=+180bp)，其余跟风股 r3_now=+20bp
    cum_prev[2] = 500.0
    r3_now[:n0] = 20.0
    r3_now[2] = 180.0

    # 行业 1：stock 6 (r3=+100bp) 与 stock 7 (r3=+200bp) 为前 2 名龙头，其余 r3=+10bp
    cum_prev[6] = 600.0
    cum_prev[7] = 550.0
    r3_now[n0:] = 10.0
    r3_now[6] = 100.0
    r3_now[7] = 200.0

    valid = np.ones(n, dtype=bool)
    out, singleton_cnt = compute_sector_top10pct_leader_lead_3m_loo(
        minute_idx=10,
        cum_prev=cum_prev,
        r3_now=r3_now,
        valid_prev_and_now=valid,
        valid_now=valid,
        ind_codes=ind_codes,
        prior_amount=prior_amt,
        codes=codes,
    )

    assert singleton_cnt == 1
    # 瑕疵 C1 核心断言：k_top==1 的唯一龙头 stock 2 必须严格为 np.nan（绝非 peer_mean - leader = -160）
    assert np.isnan(out[2])
    # 行业 0 非龙头股应看到 leader(180) - self(20) = +160 bp
    for j in (0, 1, 3, 4, 5):
        assert np.isclose(out[j], 160.0, atol=1e-9)

    # 行业 1 双龙头：stock 6 看到 LOO 龙头 stock 7(200) - 100 = +100；stock 7 看到 100 - 200 = -100
    assert np.isclose(out[6], 100.0, atol=1e-9)
    assert np.isclose(out[7], -100.0, atol=1e-9)
    # 行业 1 非龙头看到 (100+200)/2 - 10 = +140
    for j in range(8, n):
        assert np.isclose(out[j], 140.0, atol=1e-9)


def test_fix_c2_tiebreak_order_invariance_and_lunch_break_isolation() -> None:
    # 构造 10 只同行业股票（k_top == 1），其中 4 只股涨幅完全并列 1000.0 bp（如一字涨停）
    # stock 3 与 stock 5 事前成交额也并列 9e8，但 stock 3 代码 "000103" < "000105"，因此 stock 3 必胜出为唯一龙头
    codes = np.array([f"0001{i:02d}" for i in range(10)], dtype=object)
    ind_codes = np.zeros(10, dtype=np.int32)
    cum_prev = np.array([100.0, 1000.0, 200.0, 1000.0, 150.0, 1000.0, 1000.0, 50.0, 80.0, 90.0])
    prior_amt = np.array([1e8, 5e8, 1e8, 9e8, 1e8, 9e8, 3e8, 1e8, 1e8, 1e8])
    r3_now = np.array([10.0, 50.0, 15.0, 250.0, 20.0, 80.0, 60.0, 5.0, 0.0, -10.0])
    valid = np.ones(10, dtype=bool)

    ref_out, ref_scnt = compute_sector_top10pct_leader_lead_3m_loo(
        minute_idx=30,
        cum_prev=cum_prev,
        r3_now=r3_now,
        valid_prev_and_now=valid,
        valid_now=valid,
        ind_codes=ind_codes,
        prior_amount=prior_amt,
        codes=codes.tolist(),
    )
    assert ref_scnt == 1
    assert np.isnan(ref_out[3])  # stock 3 确定性胜出并因 k_top==1 自身置 NaN
    assert np.isclose(ref_out[0], 250.0 - 10.0, atol=1e-9)

    # 20 次随机打乱原始数组排布顺序，断言结果逆置换后 0-ULP 完全一致（含 NaN 位置）
    rng = np.random.default_rng(20261223)
    for _ in range(20):
        perm = rng.permutation(10)
        inv_perm = np.argsort(perm)
        perm_out, perm_scnt = compute_sector_top10pct_leader_lead_3m_loo(
            minute_idx=30,
            cum_prev=cum_prev[perm],
            r3_now=r3_now[perm],
            valid_prev_and_now=valid[perm],
            valid_now=valid[perm],
            ind_codes=ind_codes[perm],
            prior_amount=prior_amt[perm],
            codes=codes[perm].tolist(),
        )
        assert perm_scnt == ref_scnt
        restored = perm_out[inv_perm]
        np.testing.assert_array_equal(np.isnan(restored), np.isnan(ref_out))
        np.testing.assert_array_equal(restored[~np.isnan(ref_out)], ref_out[~np.isnan(ref_out)])

    # 午休隔离 C2：minute_idx in {0, 1, 2, 120, 121, 122} 严格全 NaN；119 (11:30) 与 123 (13:04) 正常有效
    for blocked_m in (0, 1, 2, IDX_1301, IDX_1301 + 1, IDX_1301 + 2):
        b_out, b_scnt = compute_sector_top10pct_leader_lead_3m_loo(
            minute_idx=blocked_m,
            cum_prev=cum_prev,
            r3_now=r3_now,
            valid_prev_and_now=valid,
            valid_now=valid,
            ind_codes=ind_codes,
            prior_amount=prior_amt,
            codes=codes.tolist(),
        )
        assert b_scnt == 0
        assert bool(np.all(np.isnan(b_out)))

    for ok_m in (3, 119, 123, 239):
        ok_out, ok_scnt = compute_sector_top10pct_leader_lead_3m_loo(
            minute_idx=ok_m,
            cum_prev=cum_prev,
            r3_now=r3_now,
            valid_prev_and_now=valid,
            valid_now=valid,
            ind_codes=ind_codes,
            prior_amount=prior_amt,
            codes=codes.tolist(),
        )
        assert ok_scnt == 1
        assert np.isnan(ok_out[3])
        assert bool(np.all(np.isfinite(np.delete(ok_out, 3))))


def test_le_prev_day_ring_buffer_and_beta_20d_mkt_zero_same_day_leakage() -> None:
    rng = np.random.default_rng(7)
    n_days, n_codes = 30, 6

    # 1) trait20d 环形缓冲严格 <= T-1：扰动当日 T 数据不得影响 trait20d[T]
    daily_q = rng.normal(0.0, 0.3, size=(n_days, n_codes))
    trait_a, surp_a = compute_trait20d_and_surprise_from_daily_q(daily_q, window=20)
    assert bool(np.all(np.isnan(trait_a[0])))  # 首日无历史必为 NaN

    daily_q_perturbed = daily_q.copy()
    target_t = 22
    daily_q_perturbed[target_t:] = 999.0  # 暴力污染当日及以后全部观测
    trait_b, _ = compute_trait20d_and_surprise_from_daily_q(daily_q_perturbed, window=20)
    np.testing.assert_array_equal(trait_a[target_t], trait_b[target_t])
    # 校验精确窗口 [T-20, T-1] 均值
    expected_t = np.mean(daily_q[target_t - 20 : target_t], axis=0).astype(np.float32)
    np.testing.assert_allclose(trait_a[target_t], expected_t, rtol=1e-6, atol=1e-6)
    assert bool(np.all(np.isfinite(surp_a[target_t])))

    # 2) beta_20d_mkt 严格 [T-20, T-1] 滚动 OLS Beta、停牌不足 10 日回退 1.0、截断至 [0.2, 2.5]、零当日混入
    mkt = rng.normal(0.0, 0.015, size=n_days)
    ret = np.zeros((n_days, n_codes), dtype=np.float64)
    valid = np.ones((n_days, n_codes), dtype=bool)
    # stock 0: 真 beta=1.35; stock 1: 极端高 beta=4.0 -> 截断 2.5; stock 2: 负 beta=-0.5 -> 截断 0.2
    # stock 3: 停牌仅 9 日有效 (<10) -> 回退 1.0; stock 4: 停牌 5 日剩 15 日有效 (>=10)，真 beta=0.8
    # stock 5: 满 10 日有效，真 beta=1.75
    ret[:, 0] = 1.35 * mkt
    ret[:, 1] = 4.00 * mkt
    ret[:, 2] = -0.50 * mkt
    ret[:, 3] = 1.80 * mkt
    valid[target_t - 20 : target_t - 9, 3] = False  # 窗口内仅剩 9 天有效
    ret[:, 4] = 0.80 * mkt
    valid[target_t - 20 : target_t - 15, 4] = False  # 窗口内剩 15 天有效
    ret[:, 5] = 1.75 * mkt
    valid[target_t - 20 : target_t - 10, 5] = False  # 窗口内恰 10 天有效

    betas_a = compute_rolling_beta_20d_mkt(ret, valid, mkt, [5, target_t])
    # hi=5 (< 10 历史日) 全回退 1.0
    np.testing.assert_array_equal(betas_a[0], np.ones(n_codes, dtype=np.float32))
    assert np.isclose(betas_a[1, 0], 1.35, atol=1e-5)
    assert np.isclose(betas_a[1, 1], 2.50, atol=1e-5)
    assert np.isclose(betas_a[1, 2], 0.20, atol=1e-5)
    assert np.isclose(betas_a[1, 3], 1.00, atol=1e-5)
    assert np.isclose(betas_a[1, 4], 0.80, atol=1e-5)
    assert np.isclose(betas_a[1, 5], 1.75, atol=1e-5)

    # 当日及未来收益剧烈扰动不得改变 target_t 的 beta_20d_mkt
    ret_p = ret.copy()
    mkt_p = mkt.copy()
    ret_p[target_t:] = -99.0
    mkt_p[target_t:] = 50.0
    betas_b = compute_rolling_beta_20d_mkt(ret_p, valid, mkt_p, [5, target_t])
    np.testing.assert_array_equal(betas_a, betas_b)

    # 前一日流通市值加权市场日收益零未来权重
    prev_mcap = np.tile(np.array([1e10, 2e10, 3e10, 4e10, 5e10, 6e10]), (n_days, 1))
    mkt_w = compute_xshe_mkt_daily_return(ret, valid, prev_mcap)
    assert bool(np.all(np.isfinite(mkt_w)))


def test_end_to_end_export_schema_causal_alignment_and_dev_catalog_roundtrip(tmp_path: Path) -> None:
    rng = np.random.default_rng(20261223)
    days = ("2025-09-29", "2025-09-30")
    codes = tuple([f"00{2000 + i:04d}" for i in range(8)] + [f"30{2000 + i:04d}" for i in range(6)])
    n_days, n_codes = len(days), len(codes)
    base_px = np.linspace(5.0, 35.0, n_codes)

    l1_pc = np.tile(base_px, (n_days, 1))
    l1_op = l1_pc * (1.0 + rng.normal(0.0, 0.008, size=(n_days, n_codes)))
    l1_lu = np.round(l1_pc * np.where([c.startswith("30") for c in codes], 1.2, 1.1), 2)
    l1_ld = np.round(l1_pc * np.where([c.startswith("30") for c in codes], 0.8, 0.9), 2)
    steps = rng.normal(0.0, 0.001, size=(n_days, n_codes, 240))
    close_1m = np.clip(l1_op[:, :, None] * np.exp(np.cumsum(steps, axis=2)), l1_ld[:, :, None] * 1.01, l1_lu[:, :, None] * 0.99).astype(np.float32)
    vol_1m = rng.uniform(5_000.0, 20_000.0, size=(n_days, n_codes, 240)).astype(np.float32)
    amt_1m = (vol_1m * close_1m).astype(np.float32)
    lag_amt = np.full((n_days, n_codes), 8e7, dtype=np.float64)
    lag_mcap = np.tile(np.linspace(3e9, 4e10, n_codes), (n_days, 1))
    ind_codes = np.tile(np.arange(n_codes, dtype=np.int32) % 2, (n_days, 1))
    pool_idx = np.tile(np.arange(n_codes, dtype=np.int32) % 3, (n_days, 1))
    fut_beta = np.full((n_days, n_codes), 1.1, dtype=np.float32)
    fut_ret_3m = rng.normal(0.0, 12.0, size=(n_days, 3, 240))
    base_ami = np.full((n_days, n_codes, 240), 1e-4, dtype=np.float32)
    g18_vol = np.full((n_days, n_codes, 18), 55.0, dtype=np.float32)

    out_dir = tmp_path / "bridge_out"
    mf_dir = out_dir / "minute_features"
    mf_dir.mkdir(parents=True, exist_ok=True)
    contract = _mock_bridge_contract()

    # 写出每日 minute_features Parquet
    gap_mat = np.full((n_days, n_codes), np.nan, dtype=np.float32)
    for d_i, d_str in enumerate(days):
        gap_mat[d_i] = compute_overnight_gap_barra_resid_day(
            l1_open=l1_op[d_i], l1_prev_close=l1_pc[d_i], close_0931=close_1m[d_i, :, 0],
            lag_mcap=lag_mcap[d_i], ind_codes=ind_codes[d_i],
        )
        tbl_m, diag_m = compute_day_minute_features_arrays(
            day_str=d_str, codes=codes, close_1m=close_1m[d_i], vol_1m=vol_1m[d_i], amt_1m=amt_1m[d_i],
            l1_open=l1_op[d_i], l1_prev_close=l1_pc[d_i], l1_limit_up=l1_lu[d_i], l1_limit_down=l1_ld[d_i],
            lag_amount=lag_amt[d_i], lag_mcap=lag_mcap[d_i], ind_codes=ind_codes[d_i], pool_idx=pool_idx[d_i],
            ex_ante_fut_beta=fut_beta[d_i], fut_ret_3m_bp=fut_ret_3m[d_i],
            base20_amihud_15m=base_ami[d_i], grid18_vol20_15m_bp=g18_vol[d_i], gap_barra_day=gap_mat[d_i],
        )
        assert diag_m["rows"] == n_codes * 240
        assert diag_m["lunch_120_122_non_null_count"] == 0
        # 2 个行业各 7 只股 (<=10 -> k_top==1)，234 个合法分钟 -> 2 * 234 = 468 个唯一龙头置 NaN
        assert diag_m["singleton_leader_nan_count"] == 2 * 234
        write_parquet_zstd(tbl_m, mf_dir / f"{d_str}.parquet")

    # 写出 daily_priors Parquet
    daily_feats = {col: rng.normal(0.0, 0.5, size=(n_days, n_codes)).astype(np.float32) for col in DAILY_PRIOR_FEATURE_COLUMNS}
    daily_feats["beta_20d_mkt"] = np.clip(rng.normal(1.0, 0.2, size=(n_days, n_codes)), 0.2, 2.5).astype(np.float32)
    daily_feats["overnight_gap_barra_resid_bp"] = gap_mat
    dp_tbl, dp_diag = build_daily_priors_table(
        days=days,
        all_codes=codes,
        day_active_code_indices=[np.arange(n_codes, dtype=np.int32) for _ in days],
        feature_matrices=daily_feats,
    )
    assert dp_diag["rows"] == n_days * n_codes
    assert dp_diag["beta_20d_mkt_diagnostics"]["bounds_verified"] is True
    write_parquet_zstd(dp_tbl, out_dir / "daily_priors.parquet")

    # 经冻结 DevSealedCatalog(max_date='2025-09-30') 回读验真
    v_res = verify_exported_bridge_dir(out_dir, contract, expected_days=days)
    assert v_res["schema_and_types_matched"] is True
    assert v_res["lunch_isolation_verified"] is True
    assert v_res["primary_key_unique_verified"] is True
    assert v_res["max_date_verified"] == "2025-09-30"

    # 验证消费者在 09:35:00 vs 09:35:06 的 +5s 期指对齐规则（零双重延迟）
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    t_last = cat.read_parquet(mf_dir / "2025-09-30.parquet", partition_date="2025-09-30", date_col="date")
    df_last = t_last.to_pandas()
    one_stk = df_last.loc[df_last["code"] == codes[0]].sort_values("minute_idx")
    assert int(one_stk.iloc[0]["bar_end_ns"]) == 34260000000000  # 09:31:00
    assert int(one_stk.iloc[0]["fut_avail_ns"]) == 34265000000000

    # 在 decision_at_ns = 09:35:00 (34500s): stock 用 m=4 (09:35:00)，futures 用 m=3 (09:34:05 <= 09:35:00)
    t_093500 = int(CLOCK_NS[4])
    m_stk_93500 = int(one_stk.loc[one_stk["bar_end_ns"] <= t_093500, "minute_idx"].max())
    m_fut_93500 = int(one_stk.loc[one_stk["fut_avail_ns"] <= t_093500, "minute_idx"].max())
    assert m_stk_93500 == 4 and m_fut_93500 == 3
    assert np.isfinite(one_stk.iloc[m_fut_93500]["fut_ic_im_beta_matched_lead_3m_plus5s_bp"])

    # 在 decision_at_ns = 09:34:00 (34440s): futures 用 m=2 (09:33:05)，该行 <3m 严格为 NaN
    t_093400 = int(CLOCK_NS[3])
    m_fut_93400 = int(one_stk.loc[one_stk["fut_avail_ns"] <= t_093400, "minute_idx"].max())
    assert m_fut_93400 == 2
    assert np.isnan(one_stk.iloc[m_fut_93400]["fut_ic_im_beta_matched_lead_3m_plus5s_bp"])

    # 在 decision_at_ns = 09:35:06 (R-clock 盘中唤醒): futures 立即解锁 m=4 (09:35:05 <= 09:35:06)
    t_093506 = int(CLOCK_NS[4]) + 6_000_000_000
    m_fut_93506 = int(one_stk.loc[one_stk["fut_avail_ns"] <= t_093506, "minute_idx"].max())
    assert m_fut_93506 == 4

    # 越界日期负控：写入 2025-10-08 必被 DevSealedCatalog 硬拦截
    with pytest.raises(ValueError):
        compute_day_minute_features_arrays(
            day_str="2025-10-08", codes=codes, close_1m=close_1m[0], vol_1m=vol_1m[0], amt_1m=amt_1m[0],
            l1_open=l1_op[0], l1_prev_close=l1_pc[0], l1_limit_up=l1_lu[0], l1_limit_down=l1_ld[0],
            lag_amount=lag_amt[0], lag_mcap=lag_mcap[0], ind_codes=ind_codes[0], pool_idx=pool_idx[0],
            ex_ante_fut_beta=fut_beta[0], fut_ret_3m_bp=fut_ret_3m[0],
            base20_amihud_15m=base_ami[0], grid18_vol20_15m_bp=g18_vol[0],
        )

    # 校验零证券代码元数据清单结构无误撞（含时间戳冒号写法与 schema_fields 列表）
    from research.t0_eval_fixture.wave2_c_bridge_exporter import (
        DAILY_PRIORS_ARROW_SCHEMA,
        MINUTE_FEATURES_ARROW_SCHEMA,
    )
    mock_summary = {
        "schema": "t0fp.wave2.track_c_bridge_summary.v1",
        "max_date": "2025-09-30",
        "database_queries": 0,
        "unlock_clocks_ns": {
            "prev_day": 0,
            "open_auction_09:25:03": 33903000000000,
            "first_bar_09:31:00": 34260000000000,
            "open5m_09:35:00": 34500000000000,
        },
        "daily_priors": {
            "columns": list(DAILY_PRIOR_ALL_COLUMNS),
            "schema_fields": [{"column": f.name, "dtype": str(f.type)} for f in DAILY_PRIORS_ARROW_SCHEMA],
        },
        "minute_features": {
            "columns": list(MINUTE_ALL_COLUMNS),
            "schema_fields": [{"column": f.name, "dtype": str(f.type)} for f in MINUTE_FEATURES_ARROW_SCHEMA],
        },
    }
    assert_zero_security_codes(mock_summary)


def test_hazard_limit_chase_velocity_5m_signed_lossless_encoding() -> None:
    # 验证带符号冲板速度无损编码买卖双侧：正为冲涨停、负为砸跌停、零为 0
    codes = ("000001", "000002", "000003")
    n = 3
    close_1m = np.full((n, 240), 10.0, dtype=np.float32)
    # m=10 相对 m=5：stock 0 涨 +5% (+500bp，距涨停 11.0 约 476bp)；stock 1 跌 -5% (-500bp，距跌停 9.0 约 555bp)；stock 2 持平
    close_1m[0, 10] = 10.5
    close_1m[1, 10] = 9.5
    close_1m[2, 10] = 10.0

    tbl, _ = compute_day_minute_features_arrays(
        day_str="2025-09-30",
        codes=codes,
        close_1m=close_1m,
        vol_1m=np.full((n, 240), 10_000.0, dtype=np.float32),
        amt_1m=close_1m * 10_000.0,
        l1_open=np.full(n, 10.0),
        l1_prev_close=np.full(n, 10.0),
        l1_limit_up=np.full(n, 11.0),
        l1_limit_down=np.full(n, 9.0),
        lag_amount=np.full(n, 5e7),
        lag_mcap=np.full(n, 1e10),
        ind_codes=np.zeros(n, dtype=np.int32),
        pool_idx=np.zeros(n, dtype=np.int32),
        ex_ante_fut_beta=np.ones(n, dtype=np.float32),
        fut_ret_3m_bp=np.zeros((3, 240), dtype=np.float64),
        base20_amihud_15m=np.full((n, 240), 1e-4, dtype=np.float32),
        grid18_vol20_15m_bp=np.full((n, 18), 50.0, dtype=np.float32),
    )
    df = tbl.to_pandas()
    m10 = df.loc[df["minute_idx"] == 10].sort_values("code")
    v0, v1, v2 = m10["hazard_limit_chase_velocity_5m"].to_numpy()
    dist_up_0 = 1e4 * (11.0 / 10.5 - 1.0)
    dist_dn_1 = 1e4 * (9.5 / 9.0 - 1.0)
    assert np.isclose(v0, 500.0 / (dist_up_0 + 10.0), rtol=1e-4)
    assert np.isclose(v1, -(500.0 / (dist_dn_1 + 10.0)), rtol=1e-4)
    assert v2 == 0.0


def test_track_c_xshe_direct_c1_c2_fix_consistency() -> None:
    from research.t0_eval_fixture.tests.test_track_c_xshe import (
        _make_synthetic_spread_table,
        _make_synthetic_tensors,
    )
    from research.t0_eval_fixture.track_c_xshe import (
        SECTOR_LEADER_3M_ALPHA_IDX,
        build_day_causal_market_bundle_track_c,
        extract_track_c_day_candidates_fast,
        extract_track_c_slot_features_from_causal_bundle,
    )

    tensors = _make_synthetic_tensors(n_days=2, n_codes=8)
    # 全部 8 只股归入同一行业 -> k_top = 1；让 stock 1 为明确唯一龙头
    tensors.ind_code_idx[:] = 0
    tensors.close_1m[0, :, :] = tensors.l1_prev_close[0, :, None].astype(np.float32)
    tensors.l1_open[0, :] = tensors.l1_prev_close[0, :]
    tensors.close_1m[0, 1, 1] = float(tensors.l1_prev_close[0, 1] * 1.05)
    tensors.close_1m[0, 1, 4] = float(tensors.l1_prev_close[0, 1] * 1.08)
    # 在午休前 11:28..11:30 放一个暴涨值，验证 13:01..13:03 硬置 NaN
    tensors.close_1m[0, 1, 117:120] = float(tensors.l1_prev_close[0, 1] * 1.09)

    spread_table = _make_synthetic_spread_table()
    day_out = extract_track_c_day_candidates_fast(tensors, spread_table, 0, np.zeros(8))
    c_all = np.concatenate((day_out["00"]["code_j"], day_out["300"]["code_j"]))
    m_all = np.concatenate((day_out["00"]["m_in"], day_out["300"]["m_in"]))
    a_all = np.vstack((day_out["00"]["x_alpha22"], day_out["300"]["x_alpha22"]))
    s1_935 = (c_all == 1) & (m_all == 4)
    assert np.any(s1_935)
    assert bool(np.all(np.isnan(a_all[s1_935, SECTOR_LEADER_3M_ALPHA_IDX])))

    bundle, _ = build_day_causal_market_bundle_track_c(tensors, spread_table, 0, morning_prior_by_code=np.zeros(8))
    for m_lunch in (IDX_1301, IDX_1301 + 1, IDX_1301 + 2):
        _, a22_l, _ = extract_track_c_slot_features_from_causal_bundle(bundle, int(CLOCK_NS[m_lunch]), side="sell")
        assert bool(np.all(np.isnan(a22_l[:, SECTOR_LEADER_3M_ALPHA_IDX])))
    _, a22_935, _ = extract_track_c_slot_features_from_causal_bundle(bundle, int(CLOCK_NS[4]), side="sell")
    assert np.isnan(a22_935[1, SECTOR_LEADER_3M_ALPHA_IDX])
    assert np.isfinite(a22_935[2, SECTOR_LEADER_3M_ALPHA_IDX])

