"""波次 1 双市全天快照面板 ABI、AST 裸读门禁、因果不变性证明与沪市异构双锚实证单测。"""
from __future__ import annotations

from hashlib import sha256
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
    BookDepthTable,
    T1StockInventory,
    TrialLedger,
    compute_clean_label,
    eval_kernel_sha256,
)
from research.t0_wave1_xshg.features_and_models import (
    EXPECTED_KERNEL_SHA256,
    WAVE1_XSHG_21_FEATURES,
    build_f5_forward_checkpoint_tables,
    build_paired_attribution_breakdown,
    compute_causal_futures_lead_1m,
    compute_causal_sector_peer_ret_1m,
    compute_clean_label_parallel_by_slot,
    compute_decayed_sse340_prior,
    fit_predict_heterogeneous_expanding,
    run_3day_causal_invariance_proof,
    select_causal_signal_events,
)
from research.t0_wave1_xshg.panel_runner import PROBES, project_panel_speed
from research.t0_wave1_xshg.panel_schema import (
    AM_EXIT_SESS_NS,
    CAUSAL_SNAPSHOT_FEATURE_COLS,
    DECISION_CUTOFFS_NS,
    FLAG_BOOK_VALID,
    MINUTE_NS,
    PANEL_ROW_DTYPE,
    PM_EXIT_SESS_NS,
    SECOND_NS,
    binary_to_arrow_table,
    encode_parquet_shard_bytes,
    exit_decision_ns,
    read_panel_parquet_bytes,
)


def test_frozen_kernel_sha256_and_ast_no_raw_parquet_across_wave1():
    assert eval_kernel_sha256() == EXPECTED_KERNEL_SHA256

    repo_root = Path(__file__).resolve().parents[3]
    assert scan_ast_raw_parquet_violations(repo_root / "research/t0_eval_fixture") == []
    assert scan_ast_raw_parquet_violations(repo_root / "research/t0_wave1_xshg") == []

    runner_src = (repo_root / "scripts/run_t0_wave1_xshg.py").read_text(encoding="utf-8")
    assert scan_source_for_raw_parquet_violations(runner_src, rel_path="scripts/run_t0_wave1_xshg.py") == []


def test_panel_binary_abi_224_bytes_and_dev_catalog_parquet_roundtrip():
    assert PANEL_ROW_DTYPE.itemsize == 224

    rows = np.zeros(3, dtype=PANEL_ROW_DTYPE)
    rows["decision_at_ns"] = [DECISION_CUTOFFS_NS[0], DECISION_CUTOFFS_NS[1], DECISION_CUTOFFS_NS[15]]
    rows["max_feature_available_at_ns"] = rows["decision_at_ns"] - 10_000_000
    rows["code_idx"] = [0, 1, 2]
    rows["market_board"] = [0, 1, 3]
    rows["slot_id"] = [0, 1, 15]
    rows["state_flags"] = FLAG_BOOK_VALID
    rows["pre_bid1"] = [10.0, 45.5, 22.1]
    rows["pre_ask1"] = [10.02, 45.58, 22.14]
    rows["snap_book_slope_buy"] = [0.42, 0.08, 0.25]
    rows["entry_1m_vwap"] = [10.01, 45.55, 22.12]
    rows["entry_1m_volume"] = [5000.0, 1200.0, 3400.0]

    codes = ["600000", "688001", "300750"]
    tbl = binary_to_arrow_table(
        "2024-06-03",
        codes,
        rows.tobytes(),
        metadata={"t0fp_date": "2024-06-03", "t0fp_identity": "abc"},
    )
    pq_bytes = encode_parquet_shard_bytes(tbl)

    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    rt = read_panel_parquet_bytes(cat, pq_bytes, day="2024-06-03")
    assert len(rt) == 3
    assert rt["code"].to_pylist() == codes
    np.testing.assert_array_equal(rt["decision_at_ns"].to_numpy(), rows["decision_at_ns"])
    np.testing.assert_array_equal(rt["max_feature_available_at_ns"].to_numpy(), rows["max_feature_available_at_ns"])
    np.testing.assert_allclose(rt["pre_bid1"].to_numpy(), [10.0, 45.5, 22.1], atol=1e-5)
    np.testing.assert_allclose(rt["pre_ask1"].to_numpy(), [10.02, 45.58, 22.14], atol=1e-5)
    np.testing.assert_allclose(rt["entry_1m_vwap"].to_numpy(), [10.01, 45.55, 22.12], atol=1e-3)
    np.testing.assert_allclose(rt["snap_book_slope_buy"].to_numpy(), [0.42, 0.08, 0.25], atol=2e-3)

    rt_sub = read_panel_parquet_bytes(
        cat,
        pq_bytes,
        day="2024-06-03",
        columns=["code", "pre_ask1", "max_feature_available_at_ns"],
    )
    assert rt_sub.column_names == ["code", "pre_ask1", "max_feature_available_at_ns"]
    np.testing.assert_allclose(rt_sub["pre_ask1"].to_numpy(), [10.02, 45.58, 22.14], atol=1e-5)
    np.testing.assert_array_equal(rt_sub["max_feature_available_at_ns"].to_numpy(), rows["max_feature_available_at_ns"])

    # 越界日期必须被物理二极管直接阻断
    with pytest.raises(Exception):
        read_panel_parquet_bytes(cat, pq_bytes, day="2025-10-01")


def test_exit_clock_transitions_and_speed_gate_projection():
    # 09:31 +15m -> 09:46; 10:35 +60m -> 13:05 (跨午休); 14:15 +60m -> 14:56 (收盘前封顶)
    assert exit_decision_ns(571 * MINUTE_NS, 0) == 586 * MINUTE_NS
    assert exit_decision_ns(635 * MINUTE_NS, 2) == 785 * MINUTE_NS
    assert exit_decision_ns(855 * MINUTE_NS, 2) == PM_EXIT_SESS_NS
    assert exit_decision_ns(575 * MINUTE_NS, 3) == AM_EXIT_SESS_NS
    assert exit_decision_ns(785 * MINUTE_NS, 3) == PM_EXIT_SESS_NS

    metrics = [
        {"date": PROBES[0], "wall_s": 7.2, "parquet_bytes": 2_800_000, "text_transport_verified": True},
        {"date": PROBES[1], "wall_s": 6.8, "parquet_bytes": 2_600_000},
        {"date": PROBES[2], "wall_s": 8.5, "parquet_bytes": 3_400_000},
    ]
    proj = project_panel_speed(metrics, setup_s=4.0, batch_wall_s=8.8, aux_3d_s=0.3, day_lanes=3)
    assert proj["passed"] is True
    assert proj["graham_projected_425d_s"] <= 1500.0
    assert proj["projected_max_bytes"] < 1_800_000_000
    assert_zero_security_codes(proj)


def test_slot_parallel_clean_label_bit_identical_to_monolithic_eval_kernel():
    rng = np.random.default_rng(77)
    days = [f"2024-06-{d:02d}" for d in (3, 4, 5, 6, 7)]
    rows_list = []
    for d in days:
        for slot_i in (0, 1, 2):
            for c_i in range(8):
                mid_in = 20.0 + c_i
                mid_out = mid_in * (1.0 + rng.normal(0.0, 0.006))
                rows_list.append({
                    "date": d,
                    "slot_id": slot_i,
                    "slot_key": f"slot_{slot_i:02d}",
                    "b_in": mid_in - 0.01,
                    "a_in": mid_in + 0.01,
                    "b_out": mid_out - 0.01,
                    "a_out": mid_out + 0.01,
                    "ind": "IND_1" if c_i < 4 else "IND_2",
                    "mcap": 10.0 + 0.2 * c_i,
                })
    df = pd.DataFrame(rows_list)
    n = len(df)
    b_ok = np.ones(n, dtype=bool)
    b_ok[0] = False  # 注入首日锁死走 F5 跨日顺延至 2024-06-06
    f5_px = np.full(n, 19.5, dtype=np.float64)
    f5_mat = df["date"].to_numpy(dtype=object).copy()
    f5_mat[0] = "2024-06-06"

    mono = compute_clean_label(
        dates=df["date"].to_numpy(object),
        entry_bid1=df["b_in"].to_numpy(np.float32),
        entry_ask1=df["a_in"].to_numpy(np.float32),
        exit_bid1=df["b_out"].to_numpy(np.float32),
        exit_ask1=df["a_out"].to_numpy(np.float32),
        exit_bid_ok=b_ok,
        exit_ask_ok=np.ones(n, dtype=bool),
        side="buy",
        slot_keys=df["slot_key"].to_numpy(object),
        industry_codes=df["ind"].to_numpy(object),
        log_mcap=df["mcap"].to_numpy(np.float32),
        f5_settlement_prices=f5_px.astype(np.float32),
        f5_maturity_dates=f5_mat,
        delisted=np.zeros(n, dtype=bool),
        terminal_mark_prices=np.full(n, 20.0, dtype=np.float32),
    )
    par = compute_clean_label_parallel_by_slot(
        dates=df["date"].to_numpy(object),
        slot_ids=df["slot_id"].to_numpy(np.int32),
        entry_bid1=df["b_in"].to_numpy(np.float32),
        entry_ask1=df["a_in"].to_numpy(np.float32),
        exit_bid1=df["b_out"].to_numpy(np.float32),
        exit_ask1=df["a_out"].to_numpy(np.float32),
        exit_bid_ok=b_ok,
        exit_ask_ok=np.ones(n, dtype=bool),
        side="buy",
        industry_codes=df["ind"].to_numpy(object),
        log_mcap=df["mcap"].to_numpy(np.float32),
        f5_settlement_prices=f5_px.astype(np.float32),
        f5_maturity_dates=f5_mat,
        delisted=np.zeros(n, dtype=bool),
        terminal_mark_prices=np.full(n, 20.0, dtype=np.float32),
        max_workers=4,
    )
    np.testing.assert_array_equal(par["standardized_label"], mono.standardized_label.astype(np.float32))
    np.testing.assert_array_equal(par["maturity_dates"], mono.maturity_dates)


def test_3day_causal_invariance_proof_and_pre0935_sse340_zeroing():
    # 验证 < 09:35:00 时早盘 SSE340 衰减先验严格为 0，>= 09:35:00 指数衰减
    t_arr = np.array([571 * MINUTE_NS, 575 * MINUTE_NS, 620 * MINUTE_NS], dtype=np.int64)
    prior_dec = compute_decayed_sse340_prior(t_arr, np.array([2.0, 2.0, 2.0]))
    assert prior_dec[0] == 0.0
    assert prior_dec[1] == pytest.approx(2.0)
    assert prior_dec[2] == pytest.approx(1.0)  # 09:35 -> 10:20 恰好 45 分钟半衰期

    # 构造 3 代表日合成面板、期货与早盘先验，跑通完整 12 截点 assert_causal_invariance + 1-tick 投毒负控
    rng = np.random.default_rng(2026)
    codes = ["600010", "600020", "688010", "688020"]
    code_to_j = {c: idx for idx, c in enumerate(codes)}
    panel_by_day = {}
    fut_by_day = {}
    ind_by_day = {}
    sse_by_day = {}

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
        f_ts = np.array([t + 5 * SECOND_NS for t in range(571 * MINUTE_NS, 895 * MINUTE_NS, MINUTE_NS)], dtype=np.int64)
        fut_by_day[d] = {
            "avail_ns": f_ts,
            "IF": rng.normal(0.0, 4.0, len(f_ts)),
            "IH": rng.normal(0.0, 3.5, len(f_ts)),
            "IM": rng.normal(0.0, 6.0, len(f_ts)),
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


def test_f5_forward_checkpoint_and_heterogeneous_dual_anchor_trial_ledger(tmp_path: Path):
    days = ["2024-06-27", "2024-06-28", "2024-07-01", "2024-07-02", "2024-07-03", "2024-08-01", "2024-09-02"]
    oof_days = ("2024-07-01", "2024-07-02", "2024-07-03", "2024-08-01", "2024-09-02")
    ckpt_ns = np.array([575 * MINUTE_NS, 689 * MINUTE_NS, 896 * MINUTE_NS], dtype=np.int64)
    # 2 只股票 (0: 600000, 1: 688001)
    b1 = np.full((len(days), 3, 2), 50.0, dtype=np.float32)
    a1 = np.full((len(days), 3, 2), 50.04, dtype=np.float32)
    # 在第 2 日 (2024-07-01) ckpt 1 (11:29) 锁死跌停 (bid1=0)，直至第 3 日 (2024-07-02) ckpt 0 在 46.0 开板
    b1[2, 1, 1] = 0.0
    b1[2, 2, 1] = 0.0
    b1[3, 0, 1] = 46.0
    a1[3, 0, 1] = 46.1

    f5_tab = build_f5_forward_checkpoint_tables(
        days,
        ckpt_ns,
        b1,
        a1,
        np.zeros((len(days), 2), dtype=bool),
        np.ones((len(days), 2), dtype=np.float64),
        np.full((len(days), 2), 50.0, dtype=np.float64),
    )
    # 2024-07-01 (day_idx=2) ckpt=1 买单跌停锁死后，顺延至 day_idx=3 (2024-07-02) ckpt 0 (09:35)
    assert int(f5_tab["buy_f5_day_idx"][2, 1, 1]) == 3
    assert int(f5_tab["buy_f5_clock_ns"][2, 1, 1]) == 575 * MINUTE_NS
    assert float(f5_tab["buy_f5_exec_px"][2, 1, 1]) == pytest.approx(46.0)

    # 验证沪市 TrialLedger 从 0 -> 1 精确登记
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
