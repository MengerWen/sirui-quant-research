"""波次 1 沪市全天无损快照面板 ABI、因果红线 (R1-1..R1-9)、对称在线 PAVA 与双锚点实证单测。"""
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
    TrialLedger,
    compute_clean_label,
    eval_kernel_sha256,
)
from research.t0_wave1_xshg import features_and_models as fm
from research.t0_wave1_xshg.features_and_models import (
    EXPECTED_KERNEL_SHA256,
    SSE340_ARM1B_AVAILABLE_AT_NS,
    SYMMETRIC_PAVA_GATE_CONFIG,
    WAVE1_XSHG_21_FEATURES,
    FoldCausalLabelView,
    build_f5_forward_checkpoint_tables,
    calibrate_online_pava_and_net_edge,
    compute_causal_futures_lead_1m,
    compute_causal_sector_peer_ret_1m,
    compute_clean_label_parallel_by_slot,
    compute_decayed_sse340_prior,
    extract_spec_position_mode,
    fit_predict_heterogeneous_expanding,
    lookup_f5_settlement,
    run_3day_causal_invariance_proof,
    run_xshg_wave1_empirical_evaluation,
    select_causal_signal_events_pava,
    validate_primary_ledger_contract,
)
from research.t0_eval_fixture.wave_spec_schema import load_and_validate_wave_spec
from research.t0_wave1_xshg.panel_runner import PROBES, project_panel_speed
from research.t0_wave1_xshg.panel_schema import (
    AM_EXIT_SESS_NS,
    CAUSAL_SNAPSHOT_FEATURE_COLS,
    DECISION_CUTOFFS_NS,
    FLAG_BOOK_VALID,
    LOSSLESS_FLOAT32_COLS,
    MINUTE_NS,
    NO_LIMIT_DIST_BP,
    PANEL_ROW_DTYPE,
    PM_EXIT_SESS_NS,
    SECOND_NS,
    assert_lossless_panel_roundtrip,
    binary_to_arrow_table,
    encode_parquet_shard_bytes,
    exit_decision_ns,
    read_panel_parquet_bytes,
)


def test_frozen_kernel_sha256_and_ast_no_raw_parquet_and_no_configure_sql():
    assert eval_kernel_sha256() == EXPECTED_KERNEL_SHA256

    repo_root = Path(__file__).resolve().parents[3]
    assert scan_ast_raw_parquet_violations(repo_root / "research/t0_eval_fixture") == []
    assert scan_ast_raw_parquet_violations(repo_root / "research/t0_wave1_xshg") == []

    runner_src = (repo_root / "scripts/run_t0_wave1_xshg.py").read_text(encoding="utf-8")
    assert scan_source_for_raw_parquet_violations(runner_src, rel_path="scripts/run_t0_wave1_xshg.py") == []

    # 断言 3: panel_runner.py 与 scripts/run_t0_wave1_xshg.py 彻底不含 configure_account_sql 调用，
    # 且 t0_stage0_inputs.py 彻底不含跨日范围 SQL
    panel_runner_src = (repo_root / "research/t0_wave1_xshg/panel_runner.py").read_text(encoding="utf-8")
    assert "configure_account_sql" not in panel_runner_src
    assert "configure_account_sql" not in runner_src

    l1_src = (repo_root / "scripts/t0_stage0_inputs.py").read_text(encoding="utf-8")
    assert "date >=" not in l1_src and "date <=" not in l1_src

    # 断言 10: features_and_models.py 严禁 unlink 删除 trial_ledger.json
    fm_src = (repo_root / "research/t0_wave1_xshg/features_and_models.py").read_text(encoding="utf-8")
    assert ".unlink(" not in fm_src


def test_r1_6_lossless_float32_panel_parquet_roundtrip_zero_error():
    """断言 4 (R1-6): 全部 22 特征与进出场价格/成交量相对原始 float32 往返误差严格 == 0.0。"""
    assert PANEL_ROW_DTYPE.itemsize == 224

    rng = np.random.default_rng(12345)
    n = 16
    rows = np.zeros(n, dtype=PANEL_ROW_DTYPE)
    rows["decision_at_ns"] = [DECISION_CUTOFFS_NS[i % 16] for i in range(n)]
    rows["max_feature_available_at_ns"] = rows["decision_at_ns"] - 12_345_678
    rows["code_idx"] = np.arange(n, dtype=np.uint32)
    rows["market_board"] = [0 if i % 2 == 0 else 1 for i in range(n)]
    rows["slot_id"] = np.arange(n, dtype=np.uint8)
    rows["state_flags"] = FLAG_BOOK_VALID
    # 故意覆盖 1.50 元主板低价股与任意小数 VWAP，验证无 1/512 定点量化失真
    rows["pre_bid1"] = rng.uniform(1.48, 125.73, size=n).astype(np.float32)
    rows["pre_ask1"] = (rows["pre_bid1"] + rng.uniform(0.01, 0.05, size=n)).astype(np.float32)
    rows["last_price"] = (rows["pre_bid1"] + 0.005).astype(np.float32)
    rows["turnover_1m_rmb"] = rng.uniform(12345.67, 9876543.21, size=n).astype(np.float32)
    rows["turnover_3m_rmb"] = rng.uniform(34567.89, 29876543.21, size=n).astype(np.float32)
    rows["entry_1m_vwap"] = (rows["pre_bid1"] + rng.uniform(0.0001, 0.0199, size=n)).astype(np.float32)
    rows["entry_1m_volume"] = rng.uniform(100.0, 999999.0, size=n).astype(np.float32)
    for fc in CAUSAL_SNAPSHOT_FEATURE_COLS:
        vals = rng.normal(0.0, 12.34567, size=n).astype(np.float32)
        vals[0] = np.nan
        rows[fc] = vals
    rows["dist_to_limit_up_bp"][1] = np.float32(NO_LIMIT_DIST_BP)
    rows["dist_to_limit_down_bp"][1] = np.float32(NO_LIMIT_DIST_BP)
    rows["exit_bid1"] = rng.uniform(1.45, 130.0, size=(n, 4)).astype(np.float32)
    rows["exit_ask1"] = (rows["exit_bid1"] + 0.02).astype(np.float32)
    rows["exit_vwap_1m"] = (rows["exit_bid1"] + rng.uniform(0.0003, 0.015, size=(n, 4))).astype(np.float32)
    rows["exit_vol_1m"] = rng.uniform(200.0, 500000.0, size=(n, 4)).astype(np.float32)
    rows["close_1456_bid1"] = rng.uniform(1.46, 128.0, size=n).astype(np.float32)
    rows["close_1456_ask1"] = (rows["close_1456_bid1"] + 0.01).astype(np.float32)

    codes = [f"60{i:04d}" if i % 2 == 0 else f"688{i:03d}" for i in range(n)]
    tbl = binary_to_arrow_table(
        "2024-06-03",
        codes,
        rows.tobytes(),
        metadata={"t0fp_date": "2024-06-03", "t0fp_identity": "lossless_test"},
    )
    pq_bytes = encode_parquet_shard_bytes(tbl)

    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    rt = read_panel_parquet_bytes(cat, pq_bytes, day="2024-06-03")
    assert len(rt) == n
    assert rt["code"].to_pylist() == codes
    assert assert_lossless_panel_roundtrip(tbl, rt) == 0.0
    for col in LOSSLESS_FLOAT32_COLS:
        np.testing.assert_array_equal(
            rt[col].to_numpy(zero_copy_only=False),
            tbl[col].to_numpy(zero_copy_only=False),
        )

    # 越界日期必须被物理二极管直接阻断
    with pytest.raises(Exception):
        read_panel_parquet_bytes(cat, pq_bytes, day="2025-10-01")


def test_r1_1_cross_fold_f5_tampering_zero_leakage():
    """断言 5 (R1-1): 人为将折前训练日 1 只跨折 F5 锁死股的折内开板清算价篡改 x10，
    断言该折 tr_ids 上所有训练标签、在线 PAVA 校准与模型预测逐位差 == 0.0。
    """
    rng = np.random.default_rng(202612)
    # 2024-06-24..28 (训练折) + 2024-07-01..03 (预测折 first_day='2024-07-01')
    days = [
        "2024-05-06", "2024-05-07", "2024-05-08",
        "2024-06-26", "2024-06-27", "2024-06-28",
        "2024-07-01", "2024-07-02", "2024-07-03",
    ]
    n_stocks = 18
    rows = []
    for d in days:
        for s_i in range(n_stocks):
            mid_in = 15.0 + s_i
            mid_out = mid_in * (1.0 + rng.normal(0.0, 0.008))
            rows.append({
                "date": d,
                "slot_id": 1,
                "trig": 0,
                "is_star": s_i >= 12,
                "b_in": mid_in - 0.01,
                "a_in": mid_in + 0.01,
                "b_out": mid_out - 0.01,
                "a_out": mid_out + 0.01,
                "ind": "IND_A" if s_i < 9 else "IND_B",
                "mcap": 10.0 + 0.15 * s_i,
            })
    df = pd.DataFrame(rows)
    n = len(df)
    X = rng.normal(0.0, 1.0, size=(n, 5)).astype(np.float32)

    # 在 2024-06-28 (折前最后一天) 第 0 只股票 (IND_A) 制造跨折 F5 锁死，成熟日为 2024-07-05 (>= first_day='2024-07-01')
    target_row = int(df.index[(df["date"] == "2024-06-28")].tolist()[0])
    b_ok = np.ones(n, dtype=bool)
    b_ok[target_row] = False
    f5_mat = df["date"].to_numpy(dtype=object).copy()
    f5_mat[target_row] = "2024-07-05"

    def _run_pipeline(f5_price_val: float):
        f5_px = np.full(n, 15.0, dtype=np.float64)
        f5_px[target_row] = f5_price_val
        lbl = compute_clean_label_parallel_by_slot(
            dates=df["date"].to_numpy(object),
            slot_ids=df["slot_id"].to_numpy(np.int32),
            trigger_kind=df["trig"].to_numpy(np.uint8),
            entry_bid1=df["b_in"].to_numpy(np.float64),
            entry_ask1=df["a_in"].to_numpy(np.float64),
            exit_bid1=df["b_out"].to_numpy(np.float64),
            exit_ask1=df["a_out"].to_numpy(np.float64),
            exit_bid_ok=b_ok,
            exit_ask_ok=np.ones(n, dtype=bool),
            side="buy",
            industry_codes=df["ind"].to_numpy(object),
            log_mcap=df["mcap"].to_numpy(np.float64),
            f5_settlement_prices=f5_px,
            f5_maturity_dates=f5_mat,
            delisted=np.zeros(n, dtype=bool),
            terminal_mark_prices=np.full(n, 15.0, dtype=np.float64),
            max_workers=1,
        )
        view = FoldCausalLabelView(
            dates=df["date"].to_numpy(object),
            bucket_keys=lbl["bucket_keys"],
            gross_clean_bp=lbl["gross_clean_bp"],
            base_residual_bp=lbl["residual_bp"],
            hist20d_slot_vol_bp=lbl["hist20d_slot_vol_bp"],
            base_std_label=lbl["standardized_label"],
            maturity_dates=lbl["maturity_dates"],
            industry_codes=df["ind"].to_numpy(object),
            log_mcap=df["mcap"].to_numpy(np.float64),
        )
        fold_res, fold_std = view.for_fold("2024-07-01")
        _, pred_bp = fit_predict_heterogeneous_expanding(
            dates=df["date"].to_numpy(object),
            maturity_dates=lbl["maturity_dates"],
            boards_is_star=df["is_star"].to_numpy(bool),
            X=X,
            y_std=lbl["standardized_label"],
            vol_bp=lbl["hist20d_slot_vol_bp"],
            start_predict_ym="2024-06",
            num_threads=2,
            num_boost_round=15,
            min_data_in_leaf=5,
            seed=99,
            fold_causal_std_fn=lambda fd: view.for_fold(fd)[1],
        )
        pava_alpha, net_edge = calibrate_online_pava_and_net_edge(
            df["date"].to_numpy(object),
            lbl["maturity_dates"],
            pred_bp,
            lbl["residual_bp"],
            np.full(n, 5.0, dtype=np.float64),
            n_bins=10,
            min_history_rows=10,
            fold_causal_residual_fn=lambda fd: view.for_fold(fd)[0],
        )
        return lbl, fold_res, fold_std, pred_bp, pava_alpha, net_edge

    lbl_a, fres_a, fstd_a, pred_a, pava_a, edge_a = _run_pipeline(10.0)
    lbl_b, fres_b, fstd_b, pred_b, pava_b, edge_b = _run_pipeline(100.0)  # 篡改 x10！

    # 反证：未隔离的原始 base residual 在 2024-06-28 上确实被污染了
    matured_0628 = np.flatnonzero((df["date"].to_numpy(object) == "2024-06-28") & (f5_mat < "2024-07-01"))
    assert float(np.max(np.abs(lbl_a["residual_bp"][matured_0628] - lbl_b["residual_bp"][matured_0628]))) > 100.0

    # 硬断言：经 FoldCausalLabelView 修复后，该折全部已成熟训练标签、模型预测与 PAVA 校准逐位差 == 0.0！
    tr_ids = np.flatnonzero((df["date"].to_numpy(object) < "2024-07-01") & (f5_mat < "2024-07-01"))
    val_ids = np.flatnonzero(df["date"].to_numpy(object) >= "2024-07-01")
    assert float(np.max(np.abs(fres_a[tr_ids] - fres_b[tr_ids]))) == 0.0
    assert float(np.max(np.abs(fstd_a[tr_ids] - fstd_b[tr_ids]))) == 0.0
    assert float(np.max(np.abs(pred_a[val_ids] - pred_b[val_ids]))) == 0.0
    assert float(np.max(np.abs(pava_a[val_ids] - pava_b[val_ids]))) == 0.0
    assert float(np.max(np.abs(edge_a[val_ids] - edge_b[val_ids]))) == 0.0


def test_r1_2_grid_vs_wakeup_cross_section_isolation():
    """断言 6 (R1-2): 篡改当日 t > 10:05 任意唤醒行收益，断言 10:05 固定网格行 residual_bp 逐位差 == 0.0。"""
    rng = np.random.default_rng(42)
    days = ["2024-06-03", "2024-06-04", "2024-06-05"]
    recs = []
    for d in days:
        for c_i in range(10):
            # 固定 10:05 网格行 (slot_id=5, trigger_kind=0)
            recs.append({
                "date": d, "slot_id": 5, "trig": 0,
                "b_in": 20.0 + c_i, "a_in": 20.02 + c_i,
                "b_out": (20.0 + c_i) * (1.0 + rng.normal(0.0, 0.005)),
                "a_out": (20.02 + c_i) * (1.0 + rng.normal(0.0, 0.005)),
                "ind": "IND_1" if c_i < 5 else "IND_2", "mcap": 10.0 + 0.1 * c_i,
            })
        # 10:13 异时刻唤醒行 (同样映射到 slot_id=5, 但 trigger_kind=1)
        for c_i in range(4):
            recs.append({
                "date": d, "slot_id": 5, "trig": 1,
                "b_in": 20.0 + c_i, "a_in": 20.02 + c_i,
                "b_out": (20.0 + c_i) * 1.03,
                "a_out": (20.02 + c_i) * 1.03,
                "ind": "IND_1" if c_i < 2 else "IND_2", "mcap": 10.0 + 0.1 * c_i,
            })
    df = pd.DataFrame(recs)
    n = len(df)

    def _calc(wake_bump: float):
        b_out = df["b_out"].to_numpy(np.float64).copy()
        a_out = df["a_out"].to_numpy(np.float64).copy()
        w_mask = df["trig"].to_numpy(np.uint8) > 0
        b_out[w_mask] *= wake_bump
        a_out[w_mask] *= wake_bump
        return compute_clean_label_parallel_by_slot(
            dates=df["date"].to_numpy(object),
            slot_ids=df["slot_id"].to_numpy(np.int32),
            trigger_kind=df["trig"].to_numpy(np.uint8),
            entry_bid1=df["b_in"].to_numpy(np.float64),
            entry_ask1=df["a_in"].to_numpy(np.float64),
            exit_bid1=b_out,
            exit_ask1=a_out,
            exit_bid_ok=np.ones(n, dtype=bool),
            exit_ask_ok=np.ones(n, dtype=bool),
            side="buy",
            industry_codes=df["ind"].to_numpy(object),
            log_mcap=df["mcap"].to_numpy(np.float64),
            f5_settlement_prices=np.full(n, 20.0),
            f5_maturity_dates=df["date"].to_numpy(object),
            delisted=np.zeros(n, dtype=bool),
            terminal_mark_prices=np.full(n, 20.0),
            max_workers=2,
        )

    res1 = _calc(1.0)
    res2 = _calc(1.5)  # 极端篡改唤醒行收益 +50%
    grid_rows = df["trig"].to_numpy(np.uint8) == 0
    assert float(np.max(np.abs(res1["residual_bp"][grid_rows] - res2["residual_bp"][grid_rows]))) == 0.0
    assert float(np.max(np.abs(res1["standardized_label"][grid_rows] - res2["standardized_label"][grid_rows]))) == 0.0


def test_r1_4_multisource_timestamps_futures_lag_and_3day_causal_proof():
    """断言 7 (R1-4): 期指 +5s 缓冲 (09:31 严格 0.0)、Arm 1B SSE340 09:35:05 可用 (09:35:00 置 0)、
    同伴最大可用时戳精确追踪，以及 3 代表日 12 截点 assert_causal_invariance 全绿。
    """
    # 1. Arm 1B SSE340: 09:31 与 09:35:00 严格置 0，09:35:05 激活，10:20:05 恰好半衰期
    t_arr = np.array([
        571 * MINUTE_NS,
        575 * MINUTE_NS,
        SSE340_ARM1B_AVAILABLE_AT_NS,
        SSE340_ARM1B_AVAILABLE_AT_NS + 45 * MINUTE_NS,
    ], dtype=np.int64)
    prior_dec = compute_decayed_sse340_prior(t_arr, np.array([2.0, 2.0, 2.0, 2.0]))
    assert prior_dec[0] == 0.0
    assert prior_dec[1] == 0.0
    assert prior_dec[2] == pytest.approx(2.0)
    assert prior_dec[3] == pytest.approx(1.0)

    # 2. 期指 +5s 缓冲: 09:31 bar 于 09:31:05 到达，故 09:31:00 领滞严格 == 0.0 且 used_avail == 0
    f_ts = np.array([571 * MINUTE_NS + 5 * SECOND_NS, 572 * MINUTE_NS + 5 * SECOND_NS], dtype=np.int64)
    f_lead, f_used = compute_causal_futures_lead_1m(
        np.array([571 * MINUTE_NS, 571 * MINUTE_NS + 10 * SECOND_NS], dtype=np.int64),
        np.array([0.0, 0.0]),
        np.array([25.0, 10.0]),
        f_ts,
        np.array([40.0, 50.0]),
        np.array([40.0, 50.0]),
        np.array([40.0, 50.0]),
        return_used_avail=True,
    )
    assert f_lead[0] == 0.0 and int(f_used[0]) == 0
    assert f_lead[1] == pytest.approx(30.0) and int(f_used[1]) == int(f_ts[0])

    # 3. 留一法同伴收益返回精确同伴最大可用时戳
    p_ret, p_max_av = compute_causal_sector_peer_ret_1m(
        np.array([100, 150, 120], dtype=np.int64),
        np.array([200, 200, 200], dtype=np.int64),
        np.array([0, 1, 2], dtype=np.int32),
        np.array([7, 7, 7], dtype=np.int32),
        np.array([10.0, 20.0, 30.0]),
        is_grid=np.array([True, True, True]),
        return_max_avail=True,
    )
    assert p_ret.tolist() == pytest.approx([25.0, 20.0, 15.0])
    assert p_max_av.tolist() == [150, 120, 150]

    # 4. 3 代表日 12 截点 assert_causal_invariance + 1-tick 投毒负控
    rng = np.random.default_rng(2026)
    codes = ["600010", "600020", "688010", "688020"]
    code_to_j = {c: idx for idx, c in enumerate(codes)}
    panel_by_day, fut_by_day, ind_by_day, sse_by_day = {}, {}, {}, {}

    for d in PROBES:
        recs = []
        for slot_i, cut_ns in enumerate(DECISION_CUTOFFS_NS):
            for c_i, c in enumerate(codes):
                row = {
                    "code": c,
                    "market_board": 1 if c.startswith("688") else 0,
                    "slot_id": slot_i,
                    "trigger_kind": 0,
                    "decision_at_ns": cut_ns,
                    "max_feature_available_at_ns": cut_ns - 200_000_000,
                    "turnover_3m_rmb": float(500_000.0 + 50_000.0 * c_i),
                }
                for fc in CAUSAL_SNAPSHOT_FEATURE_COLS:
                    row[fc] = float(rng.normal(0.0, 5.0))
                recs.append(row)
        panel_by_day[d] = pd.DataFrame(recs)
        fts = np.array([t + 5 * SECOND_NS for t in range(571 * MINUTE_NS, 895 * MINUTE_NS, MINUTE_NS)], dtype=np.int64)
        fut_by_day[d] = {
            "avail_ns": fts,
            "IF": rng.normal(0.0, 4.0, len(fts)),
            "IH": rng.normal(0.0, 3.5, len(fts)),
            "IM": rng.normal(0.0, 6.0, len(fts)),
        }
        ind_by_day[d] = {"600010": 0, "600020": 0, "688010": 1, "688020": 1}
        sse_by_day[d] = (np.arange(4, dtype=np.int32), rng.normal(0.0, 0.3, (4, 340)).astype(np.float32))

    proof = run_3day_causal_invariance_proof(
        panel_by_probe_day=panel_by_day,
        futures_by_day=fut_by_day,
        industry_by_day=ind_by_day,
        sse340_by_day=sse_by_day,
        code_to_j=code_to_j,
    )
    assert proof["all_passed"] is True
    assert proof["total_checks"] == 12
    assert proof["max_abs_diff_truncation"] == 0.0
    assert proof["max_abs_diff_perturbation"] == 0.0
    assert proof["all_poison_1tick_negative_controls_caught"] is True
    assert_zero_security_codes(proof)


def test_r1_5_online_pava_monotonicity_and_symmetric_gate():
    """断言 8 (R1-5): 在线 PAVA 强制入口排序断言、逐点单调保序校准，并拒绝 require_positive_edge=False。"""
    # 非单调 dates 必须报错
    with pytest.raises(ValueError):
        calibrate_online_pava_and_net_edge(
            np.array(["2024-07-02", "2024-07-01"], dtype=object),
            np.array(["2024-07-02", "2024-07-01"], dtype=object),
            np.array([10.0, 20.0]),
            np.array([10.0, 20.0]),
            np.array([5.0, 5.0]),
        )

    rng = np.random.default_rng(7)
    n_pre, n_oof = 300, 100
    dates = np.array(["2024-06-15"] * n_pre + ["2024-07-02"] * n_oof, dtype=object)
    raw_pred = np.concatenate([rng.normal(0.0, 20.0, n_pre), np.linspace(-30.0, 40.0, n_oof)])
    clean_res = 0.8 * raw_pred + rng.normal(0.0, 5.0, n_pre + n_oof)
    hs = np.full(n_pre + n_oof, 4.0)

    alpha, edge = calibrate_online_pava_and_net_edge(
        dates, dates, raw_pred, clean_res, hs, n_bins=20, min_history_rows=100
    )
    # OOF 折内预测单调递增 => PAVA 校准输出严格非递减
    assert np.all(np.diff(alpha[n_pre:]) >= -1e-12)
    assert np.allclose(edge[n_pre:], alpha[n_pre:] - (6.8 + 4.0))

    # 必须拒绝 require_positive_edge=False
    bad_cfg = dict(SYMMETRIC_PAVA_GATE_CONFIG, require_positive_edge=False)
    with pytest.raises(ValueError):
        select_causal_signal_events_pava(
            oof_mask=np.array([True]),
            dates=np.array(["2024-07-02"], dtype=object),
            codes=np.array(["600000"], dtype=object),
            boards_is_star=np.array([False]),
            decision_at_ns=np.array([575 * MINUTE_NS], dtype=np.int64),
            actual_max_feat_avail_ns=np.array([575 * MINUTE_NS], dtype=np.int64),
            pre_bid1=np.array([10.0]), pre_ask1=np.array([10.02]),
            spread_bp=np.array([20.0]), prior20_3m_med_rmb=np.array([1e6]),
            entry_1m_vwap=np.array([10.01]), entry_1m_vol=np.array([1000.0]),
            state_flags=np.array([FLAG_BOOK_VALID], dtype=np.uint8),
            exit_decision_at_ns=np.array([605 * MINUTE_NS], dtype=np.int64),
            exit_bid1=np.array([10.05]), exit_ask1=np.array([10.07]),
            exit_vwap_1m=np.array([10.06]), exit_vol_1m=np.array([1000.0]),
            exit_buy_locked=np.array([False]), exit_sell_locked=np.array([False]),
            f5_buy_day_idx=np.array([0]), f5_buy_clk_ns=np.array([605 * MINUTE_NS]),
            f5_buy_exec_px=np.array([10.05]),
            f5_sell_day_idx=np.array([0]), f5_sell_clk_ns=np.array([605 * MINUTE_NS]),
            f5_sell_exec_px=np.array([10.07]),
            delisted=np.array([False]), terminal_mark_unadj=np.array([10.0]),
            net_edge_buy_bp=np.array([5.0]), net_edge_sell_bp=np.array([-5.0]),
            all_days_list=["2024-07-02"],
            gate_config=bad_cfg,
        )


def test_r1_7_f5_1435_plus_15m_same_day_1456_unseal_and_trial_ledger(tmp_path: Path):
    """断言 9 (R1-7): 14:35 进场 +15m (14:50 退出锁死) 若当日 14:56 开板，必须命中当日 14:56 平仓而非跨夜 T+1；
    若当日 14:56 仍锁死，顺延至次日 T+1 并正确按复权因子折算。
    """
    days = ["2024-07-01", "2024-07-02"]
    ckpt_ns = np.array(sorted([*DECISION_CUTOFFS_NS, AM_EXIT_SESS_NS, PM_EXIT_SESS_NS]), dtype=np.int64)
    assert len(ckpt_ns) == 18
    idx_1456 = int(np.where(ckpt_ns == PM_EXIT_SESS_NS)[0][0])
    assert idx_1456 == 17

    # 2 只股票: stock 0 当日 14:56 恢复买一 48.0；stock 1 当日 14:56 仍锁死、次日 09:31 开板 22.0 (且次日 1拆2 复权 adj=2.0)
    b1 = np.full((2, 18, 2), 50.0, dtype=np.float32)
    a1 = np.full((2, 18, 2), 50.04, dtype=np.float32)
    b1[0, idx_1456, 0] = 48.0
    a1[0, idx_1456, 0] = 48.05
    b1[0, idx_1456, 1] = 0.0  # stock 1 当日 14:56 跌停锁死
    b1[1, 0, 1] = 22.0        # stock 1 次日 09:31 除权后开板 22.0 (等价于前日 44.0)
    a1[1, 0, 1] = 22.05

    cum_adj = np.array([[1.0, 1.0], [1.0, 2.0]], dtype=np.float64)
    term_mark = np.full((2, 2), 50.0, dtype=np.float64)

    f5_tab = build_f5_forward_checkpoint_tables(
        days, ckpt_ns, b1, a1, np.zeros((2, 2), dtype=bool), cum_adj, term_mark
    )

    # Case 1: 14:35 + 15m -> t_exit_ns = 14:50
    t_exit_1450 = exit_decision_ns((14 * 60 + 35) * MINUTE_NS, 0)
    assert t_exit_1450 == (14 * 60 + 50) * MINUTE_NS
    res_d, res_clk, _, res_ex = lookup_f5_settlement(
        f5_tab,
        side_tag="buy",
        day_idx=np.array([0, 0]),
        t_exit_ns=np.array([t_exit_1450, t_exit_1450]),
        code_id=np.array([0, 1]),
        ckpt_times_ns=ckpt_ns,
        cum_adj=cum_adj,
        terminal_mark_unadj=term_mark,
    )
    # stock 0 必须命中当日 (day_idx=0) 14:56 平仓，绝不跨夜！
    assert int(res_d[0]) == 0
    assert int(res_clk[0]) == int(PM_EXIT_SESS_NS)
    assert float(res_ex[0]) == pytest.approx(48.0)
    # stock 1 当日 14:56 仍锁死，顺延至次日 (day_idx=1) 09:31，复权折算 22.0 * 2.0 / 1.0 = 44.0
    assert int(res_d[1]) == 1
    assert int(res_clk[1]) == int(DECISION_CUTOFFS_NS[0])
    assert float(res_ex[1]) == pytest.approx(44.0)

    # Case 2: 14:56 自身平仓窗失败 -> t_earliest = 14:57 > 14:56 -> 必须进入次日 09:31
    res_d2, res_clk2, _, res_ex2 = lookup_f5_settlement(
        f5_tab,
        side_tag="buy",
        day_idx=np.array([0]),
        t_exit_ns=np.array([PM_EXIT_SESS_NS]),
        code_id=np.array([1]),
        ckpt_times_ns=ckpt_ns,
        cum_adj=cum_adj,
        terminal_mark_unadj=term_mark,
    )
    assert int(res_d2[0]) == 1 and int(res_clk2[0]) == int(DECISION_CUTOFFS_NS[0])
    assert float(res_ex2[0]) == pytest.approx(44.0)

    # 断言 10: 沪市 TrialLedger 从 0 -> 1 精确登记，禁止重复覆盖同一 wave_id
    ledger_p = tmp_path / "trial_ledger.json"
    tl = TrialLedger(ledger_p, market="XSHG", initial_inherited_trials=0)
    assert tl.trial_count == 0
    tl.record_wave(
        wave_id="wave1_xshg_fullday_snap_v1",
        hypothesis_family="fullday_multiclock_wakeup_snapshot_cross_asset",
        neutral_hac={"n_days": 308, "mean_delta_bp": 2.4, "se_bp": 0.9, "t_stat": 2.67, "ci95_low_bp": 0.636},
        pessimistic_hac={"n_days": 308, "mean_delta_bp": 1.1, "se_bp": 0.9, "t_stat": 1.22, "ci95_low_bp": -0.664},
    )
    assert tl.trial_count == 1
    assert_zero_security_codes(tl.to_dict())


def test_speed_gate_projection_sql_slots_2():
    metrics = [
        {"date": PROBES[0], "wall_s": 21.43, "parquet_bytes": 4_861_655, "max_roundtrip_abs_diff": 0.0, "text_transport_verified": True},
        {"date": PROBES[1], "wall_s": 18.67, "parquet_bytes": 4_656_402, "max_roundtrip_abs_diff": 0.0},
        {"date": PROBES[2], "wall_s": 23.89, "parquet_bytes": 5_148_082, "max_roundtrip_abs_diff": 0.0},
    ]
    proj = project_panel_speed(metrics, setup_s=0.6, batch_wall_s=42.6, aux_3d_s=12.0, day_lanes=2)
    assert proj["passed"] is True
    assert proj["ceiling_s"] == 5400.0
    assert proj["max_allowed_bytes"] == 2_400_000_000
    assert proj["graham_projected_425d_s"] <= 5400.0
    assert proj["projected_max_bytes"] < 2_400_000_000
    assert proj["lossless_float32_verified"] is True
    assert proj["physical_gate_basis"]["measured_425d_pure_transfer_floor_s"] == 4246.0
    assert_zero_security_codes(proj)

    # 超出 5400s（Doris 或 S3 任一瓶颈）或 2.4GB 时门禁必失败
    too_slow = [dict(m, wall_s=30.0) for m in metrics]
    assert project_panel_speed(too_slow, setup_s=0.6, batch_wall_s=60.0, aux_3d_s=12.0, day_lanes=2)["passed"] is False
    assert project_panel_speed(metrics, setup_s=0.6, batch_wall_s=42.6, aux_3d_s=42.0, day_lanes=2)["passed"] is False
    too_large = [dict(m, parquet_bytes=6_000_000) for m in metrics]
    assert project_panel_speed(too_large, setup_s=0.6, batch_wall_s=42.6, aux_3d_s=12.0, day_lanes=2)["passed"] is False


def test_eval_entry_wavespec_position_mode_precheck(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """直接覆盖 run_xshg_wave1_empirical_evaluation 预校验路径，验证 WaveSpec 无 position_mode 属性时不报错且强检口径。"""
    spec_doc = {
        "wave_id": "wave1_xshg_fullday_snap_v1",
        "hypothesis_family": "fullday_multiclock_wakeup_snapshot_cross_asset",
        "market": "XSHG",
        "boards": ["60", "688"],
        "decision_grid_rule": {
            "mode": "grid_plus_wakeup",
            "cutoffs": [
                "09:31", "09:35", "09:40", "09:45", "09:55",
                "10:05", "10:20", "10:35", "10:50", "11:05", "11:20",
                "13:05", "13:25", "13:50", "14:15", "14:35",
            ],
            "wakeup_rule": "r_clock_3s_turnover_or_cancel_burst_or_l10_imbalance_shock_at_max_E_R_le_decision_at",
        },
        "features_added": list(WAVE1_XSHG_21_FEATURES),
        "max_feature_available_rule": {
            "clock_basis": "R_clock",
            "max_offset_ns": 0,
            "rule": "max_feature_available_at_ns <= decision_at_ns",
        },
        "baseline_ref": {
            "id": "xshg_0935_single_cutoff_clean_kernel_baseline",
            "commit": "f2a5dd952b3d4d7282ae8be316895051d05c37ef",
        },
        "kill_condition": {
            "metric": "neutral_vwap_delta_ci95_low_bp",
            "operator": "<=",
            "threshold": 0.0,
            "max_consecutive_waves": 2,
        },
        "inherited_trial_count": 0,
        "max_date": DEV_MAX_DATE,
        "eval_kernel_sha256": EXPECTED_KERNEL_SHA256,
        "position_mode": "stage2_unit",
    }
    spec_path = tmp_path / "wave1_xshg_spec.json"
    spec_path.write_text(json.dumps(spec_doc), encoding="utf-8")

    spec = load_and_validate_wave_spec(spec_path, min_expected_trials=0)
    assert not hasattr(spec, "position_mode")
    assert extract_spec_position_mode(spec_path) == "stage2_unit"
    assert validate_primary_ledger_contract(spec_path, spec) == ("30m", "stage2_unit")

    # 直接调用 run_xshg_wave1_empirical_evaluation 穿过预校验阶段，断言不发生 AttributeError 并抵达 S3 初始化
    class _PrecheckReachedSentinel(RuntimeError):
        pass

    monkeypatch.setattr(fm, "verify_frozen_contracts", lambda sp, bp: (spec, object(), "book_sha_dummy"))
    monkeypatch.setattr(fm, "PayloadNativeS3", lambda bucket="wenjie": (_ for _ in ()).throw(_PrecheckReachedSentinel("precheck_ok")))
    with pytest.raises(_PrecheckReachedSentinel, match="precheck_ok"):
        run_xshg_wave1_empirical_evaluation(
            spec_path=spec_path,
            book_json_path=tmp_path / "book.json",
            sealed_dir=tmp_path / "sealed",
            out_dir=tmp_path / "out",
            num_threads=2,
        )

    # 非法 position_mode 必须被预校验拦截
    bad_spec_path = tmp_path / "bad_spec.json"
    bad_spec_path.write_text(json.dumps({**spec_doc, "position_mode": "stage3_100k_compromise"}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="沪市预冻结主台账口径违约"):
        validate_primary_ledger_contract(bad_spec_path, spec)
