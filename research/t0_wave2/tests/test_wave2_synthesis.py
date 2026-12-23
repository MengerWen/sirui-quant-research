"""波次 2 双底座零 SQL 融合与 U1-U5 正交机制全套本地单元测试。"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from algobench.ml.baseline_fill_rules import DAY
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
    AsymmetricBaselineError,
    BookDepthTable,
    CausalLeakageError,
    DilutionParadoxError,
    SignalEvent,
    TrialLedger,
    assert_causal_invariance,
    assert_symmetric_arm_gating,
    eval_kernel_sha256,
    evaluate_dual_anchor,
    restore_stock_net_edge_bp,
)
from research.t0_eval_fixture.execution import FEE_BP, _offset
from research.t0_track_b.dual_market_eval_v2 import (
    EXPECTED_BOOK_SHA256,
    EXPECTED_V2_DEV_CATALOG_SHA256,
    EXPECTED_V2_KERNEL_SHA256,
    EXPECTED_V2_WAVE_SPEC_SHA256,
    PrecomputedFoldAdmissionIndex,
    _build_grid_valid_day_sections,
    _compute_col_med_sd_lowmem,
    _evaluate_dual_with_exact_next_snap,
)
from research.t0_track_b.panel_v2_schema import (
    CUTOFF_L2_FEATURE_COLS,
    CUTOFF_L2_ROW_DTYPE,
    DECISION_CUTOFFS_NS_V2,
    FLAG_BOOK_VALID,
    FLAG_ENTRY_NEXT_BUY_LOCKED,
    HORIZON_NAMES_V2,
    MINUTE_NS,
    PANEL_V2_ROW_DTYPE,
    SECOND_NS,
    binary_to_cutoff_l2_table,
    binary_to_panel_v2_table,
    exit_1m_buy_bit,
    exit_1m_sell_bit,
    exit_decision_ns_v2,
    exit_next_buy_bit,
    exit_next_sell_bit,
)
from research.t0_wave1_xshg.features_and_models import (
    build_f5_forward_checkpoint_tables,
    lookup_f5_settlement,
)
from research.t0_wave2.dual_base_synthesis_v1 import (
    BRIDGE_DAILY_PRIORS_BY_UNLOCK,
    BRIDGE_DAILY_PRIOR_ALL_COLS,
    BRIDGE_MINUTE_FUTURES_COLS,
    BRIDGE_MINUTE_STOCK_COLS,
    LCB_95_Z,
    TRACK_C_BRIDGE_CANDIDATE_COLS,
    U2_MIN_PRIOR_LIQ_RMB,
    UNLOCK_092503_NS,
    UNLOCK_093100_NS,
    UNLOCK_093500_NS,
    WAVE2_SYMMETRIC_GATING,
    MonthlyBucketMedSdCache,
    TrackCBridgeReader,
    admit_fold_prefix,
    align_bridge_day_causal,
    build_wave2_compact_bundle,
    calibrate_monthly_fold_pava_lcb,
    compute_col_med_sd_fast,
    compute_ex_ante_roundtrip_cost_tables,
    compute_u2_wakeup_side_mask,
    extract_by_trigger_kind_summary,
    extract_daily_account_and_side_series,
    extract_wenjie_hdd_store_s3_prefix,
    fit_pava_block_hac_lcb,
    fit_predict_wave2_dual_arm_fold,
    fit_predict_wave2_fold_models,
    lookup_f5_settlement_sparse,
    precompute_exact_med_sd_by_fold,
    restore_dual_side_net_edges_pruned,
    run_wave2_causal_invariance_proof,
    run_wave2_eval,
    run_wave2_synthesis_on_dataset,
    select_u4_beta_paired_events,
    validate_bridge_contract,
    verify_wave2_frozen_contracts,
)
import scripts.run_t0_wave2 as wave2_cli

RUNTIME_ROOT = Path("E:/MG/_TaskRuntime/sirui/active/t0-fp-20261222")
REAL_SPEC_PATH = RUNTIME_ROOT / "wave2_specs" / "wave2_dual_base_synthesis_v1_spec.json"
REAL_BRIDGE_CONTRACT_PATH = RUNTIME_ROOT / "wave2_specs" / "wave2_track_c_bridge_contract.json"
REAL_BOOK_JSON_PATH = RUNTIME_ROOT / "stage0-wenjie-doris" / "book.json"


def _make_sample_spec_doc() -> dict[str, Any]:
    return {
        "wave_id": "wave2_dual_base_synthesis_rclock_orth_lcb_neutral_v1",
        "hypothesis_family": "dual_base_rclock_l2_orth23_fullcost_lcb_beta_paired_v1",
        "market": "XSHE",
        "boards": ["00", "300"],
        "eval_kernel_sha256": EXPECTED_V2_KERNEL_SHA256,
        "decision_grid_rule": {
            "mode": "grid_plus_wakeup",
            "cutoffs": [
                "09:31", "09:35", "09:40", "09:45", "09:55",
                "10:05", "10:20", "10:35", "10:50", "11:05", "11:20",
                "13:05", "13:25", "13:50", "14:15", "14:35", "14:45", "14:50",
            ],
            "wakeup_rule": "rclock_new_snap_l10_confirmed_directional_flow_shock_le_decision_at",
            "max_wakeups_per_stock_day": 12,
        },
        "features_added": [
            "auc_0915_0920_virtual_drift_bp",
            "snap_l10_imb",
            "snap_flow_signed_15s",
            "szse344_dir_taker_sweep_and_cancel_phase_ge0935",
            "fut_ic_im_beta_matched_lead_3m_plus5s_bp",
        ],
        "max_feature_available_rule": {
            "clock_basis": "R_clock",
            "max_offset_ns": 0,
            "rule": "max_feature_available_at_ns <= decision_at_ns",
        },
        "baseline_ref": {"id": "wave2_arm_w0_track_b_base"},
        "kill_condition": {
            "metric": "causal_next_snap_taker_account_daily_pnl_delta.ci95_low_bp",
            "operator": "<=",
            "threshold": 0.0,
            "max_consecutive_waves": 2,
        },
        "primary_anchor": "causal_next_snap_taker",
        "primary_horizon": "5m",
        "horizons_evaluated": list(HORIZON_NAMES_V2),
        "arm_gating_contract": {
            "varied_dimension": "features",
            "baseline_gating": dict(WAVE2_SYMMETRIC_GATING),
            "candidate_gating": dict(WAVE2_SYMMETRIC_GATING),
        },
        "inherited_trial_count": 6,
        "max_date": DEV_MAX_DATE,
        "position_mode": "stage3_100k_compromise",
    }


def _make_sample_bridge_contract_doc() -> dict[str, Any]:
    return {
        "schema": "t0fp.wave2.track_c_bridge_contract.v1",
        "max_date": DEV_MAX_DATE,
        "expected_days": 425,
        "market": "XSHE",
        "boards": ["00", "300"],
        "frozen_eval_kernel_sha256": EXPECTED_V2_KERNEL_SHA256,
        "frozen_dev_catalog_sha256": EXPECTED_V2_DEV_CATALOG_SHA256,
        "daily_priors_table": {
            "relative_path": "daily_priors.parquet",
            "primary_key": ["date", "code"],
            "columns_by_unlock_clock_ns": {k: list(cols) for k, _, cols in BRIDGE_DAILY_PRIORS_BY_UNLOCK},
            "causal_mask_rule": "unlock_clock_ns > decision_at_ns masked to NaN",
        },
        "minute_features_table": {
            "relative_dir": "minute_features",
            "file_pattern": "<YYYY-MM-DD>.parquet",
            "primary_key": ["code", "minute_idx"],
            "time_columns": {
                "date": "string YYYY-MM-DD",
                "code": "string 6-digit XSHE code",
                "minute_idx": "uint8 [0..239]",
                "bar_end_ns": "int64",
                "fut_avail_ns": "int64 = bar_end_ns + 5s",
            },
            "stock_bar_columns_float32": list(BRIDGE_MINUTE_STOCK_COLS),
            "futures_lagged_columns_float32": list(BRIDGE_MINUTE_FUTURES_COLS),
            "audit_fixes_enforced": {
                "fix_c1_singleton_leader": "k_top==1 sole leader set to NaN",
                "fix_c2_stable_tiebreak_and_lunch_isolation": "deterministic tiebreak and lunch isolation",
                "fix_b_disallowed_feature_isolation": "slice to admitted columns only",
            },
        },
    }


def _make_minute_table(day: str, codes: list[str], minute_indices: list[int], rng: np.random.Generator) -> pa.Table:
    rows_d, rows_c, rows_m, rows_be, rows_fa = [], [], [], [], []
    for c in codes:
        for m in minute_indices:
            rows_d.append(day)
            rows_c.append(c)
            rows_m.append(m)
            if m < 120:
                be_ns = ((9 * 60 + 31 + m) * 60) * SECOND_NS
            else:
                be_ns = ((13 * 60 + 1 + (m - 120)) * 60) * SECOND_NS
            rows_be.append(be_ns)
            rows_fa.append(be_ns + 5 * SECOND_NS)
    n = len(rows_d)
    cols: dict[str, Any] = {
        "date": pa.array(rows_d, type=pa.string()),
        "code": pa.array(rows_c, type=pa.string()),
        "minute_idx": pa.array(np.asarray(rows_m, dtype=np.uint8)),
        "bar_end_ns": pa.array(np.asarray(rows_be, dtype=np.int64)),
        "fut_avail_ns": pa.array(np.asarray(rows_fa, dtype=np.int64)),
    }
    for j, col in enumerate(BRIDGE_MINUTE_STOCK_COLS):
        vals = (np.asarray(rows_m, dtype=np.float32) + 1.0) * (10.0 + j) + rng.normal(0.0, 0.1, size=n).astype(np.float32)
        if col == "sector_top10pct_leader_ex_ante_lead_3m_loo_bp":
            vals = np.where(np.isin(rows_m, [120, 121, 122]), np.nan, vals).astype(np.float32)
        cols[col] = pa.array(vals)
    for col in BRIDGE_MINUTE_FUTURES_COLS:
        vals = (np.asarray(rows_m, dtype=np.float32) + 1.0) * 100.0 + rng.normal(0.0, 0.1, size=n).astype(np.float32)
        cols[col] = pa.array(vals)
    return pa.table(cols)


def _build_synthetic_local_world(
    tmp_path: Path,
    *,
    days: list[str],
    n_stocks: int = 24,
    seed: int = 20261223,
) -> tuple[Path, Path]:
    """在 tmp_path 生成完全符合 Track B Panel v2 + L2 + Track C Bridge 契约的本地合成 Parquet 世界。"""
    rng = np.random.default_rng(seed)
    panel_root = tmp_path / "panel_root"
    bridge_root = tmp_path / "bridge_root"
    (panel_root / "panel_v2").mkdir(parents=True, exist_ok=True)
    (panel_root / "cutoff_l2").mkdir(parents=True, exist_ok=True)
    (bridge_root / "minute_features").mkdir(parents=True, exist_ok=True)

    codes = [f"00{i + 1:04d}" if i < n_stocks // 2 else f"30{i + 1:04d}" for i in range(n_stocks)]
    boards = [2 if c.startswith("00") else 3 for c in codes]
    inds = [f"IND_{i % 4}" for i in range(n_stocks)]
    betas = np.linspace(0.75, 1.45, n_stocks)
    base_pxs = np.linspace(12.0, 48.0, n_stocks)
    stock_vols = np.linspace(25.0, 85.0, n_stocks)
    cutoffs_used = (0, 1, 2, 11, 16, 17)  # 覆盖 09:31, 09:35, 09:40, 13:05, 14:45, 14:50
    minute_indices = [0, 1, 2, 3, 4, 9, 120, 124, 224, 229]

    dp_rows: dict[str, list[Any]] = {"date": [], "code": [], **{c: [] for c in BRIDGE_DAILY_PRIOR_ALL_COLS}}
    ref_rows: dict[str, list[Any]] = {
        "date": [], "code": [], "close": [], "prev_close": [],
        "is_suspended": [], "industry": [], "total_turnover": [],
    }

    for d_i, d in enumerate(days):
        mkt_drift_bp = 40.0 if (d_i % 3 == 0) else -15.0
        # 1. daily_ref & daily_priors
        sig_bridge_stock = rng.normal(0.0, 1.0, size=n_stocks)
        for c_i, c in enumerate(codes):
            px = float(base_pxs[c_i] * (1.0 + 0.005 * rng.normal()))
            ref_rows["date"].append(d)
            ref_rows["code"].append(c)
            ref_rows["close"].append(px)
            ref_rows["prev_close"].append(px)
            ref_rows["is_suspended"].append(False)
            ref_rows["industry"].append(inds[c_i])
            ref_rows["total_turnover"].append(float(5e7 + c_i * 1e7))

            dp_rows["date"].append(d)
            dp_rows["code"].append(c)
            for col in BRIDGE_DAILY_PRIOR_ALL_COLS:
                if col == "beta_20d_mkt":
                    dp_rows[col].append(float(betas[c_i]))
                elif col == "szse344_dir_taker_sweep_minus_maker_prior":
                    dp_rows[col].append(float(sig_bridge_stock[c_i]))
                elif col == "morning_szse344_prior_score_raw":
                    dp_rows[col].append(float(sig_bridge_stock[c_i] * 0.8))
                else:
                    dp_rows[col].append(float(rng.normal(0.0, 1.0)))

        # 2. minute_features/<day>.parquet
        mf_tbl = _make_minute_table(d, codes, minute_indices, rng)
        pq.write_table(mf_tbl, bridge_root / "minute_features" / f"{d}.parquet", write_statistics=True)

        # 3. Panel v2 + Cutoff L2
        # 每个 cutoff 1 条网格行 + slot 1 后 30s 加 1 条盘口确认唤醒行（每 2 只股票一条）
        n_panel_rows = n_stocks * len(cutoffs_used) + (n_stocks // 2)
        rec = np.zeros(n_panel_rows, dtype=PANEL_V2_ROW_DTYPE)
        l2_rec = np.zeros(n_stocks * len(cutoffs_used), dtype=CUTOFF_L2_ROW_DTYPE)

        r_ptr = 0
        l2_ptr = 0
        for s_id in cutoffs_used:
            t_dec = DECISION_CUTOFFS_NS_V2[s_id]
            base_sig = rng.normal(0.0, 1.0, size=n_stocks)
            l2_sig = rng.normal(0.0, 1.0, size=n_stocks)
            for c_i in range(n_stocks):
                mid0 = float(base_pxs[c_i])
                hs_bp = 4.0 if boards[c_i] == 2 else 6.0
                hs_px = mid0 * hs_bp * 1e-4
                pb1 = mid0 - hs_px
                pa1 = mid0 + hs_px
                # 构造有真实正交增量的收益：轨道 B 基础 + L2 + 轨道 C 桥接先验 + 市场 Beta 漂移 + 个股波动率噪声
                true_alpha_bp = (
                    22.0 * base_sig[c_i]
                    + 14.0 * l2_sig[c_i]
                    + 26.0 * sig_bridge_stock[c_i]
                )
                ret_bp = mkt_drift_bp * betas[c_i] + true_alpha_bp + float(rng.normal(0.0, stock_vols[c_i] * 0.45))

                row = rec[r_ptr]
                row["decision_at_ns"] = t_dec
                row["max_feature_available_at_ns"] = t_dec - SECOND_NS
                row["entry_next_snap_avail_ns"] = t_dec + 3 * SECOND_NS
                row["code_idx"] = c_i
                row["market_board"] = boards[c_i]
                row["trigger_kind"] = 0
                row["slot_id"] = s_id
                row["state_flags"] = FLAG_BOOK_VALID
                row["exit_lock_flags"] = 0
                row["pre_bid1"] = pb1
                row["pre_ask1"] = pa1
                row["turnover_1m_rmb"] = 1_000_000.0
                row["turnover_3m_rmb"] = 3_000_000.0
                row["last_price"] = mid0
                row["snap_l1_imb"] = float(np.clip(0.35 * base_sig[c_i], -0.8, 0.8))
                row["snap_l3_imb"] = float(np.clip(0.40 * base_sig[c_i], -0.8, 0.8))
                row["snap_l5_imb"] = float(np.clip(0.45 * base_sig[c_i], -0.8, 0.8))
                row["snap_l10_imb"] = float(np.clip(0.50 * base_sig[c_i], -0.8, 0.8))
                row["snap_book_slope_buy"] = 0.25
                row["snap_book_slope_sell"] = 0.25
                row["snap_total_qty_overhang"] = float(np.clip(0.3 * base_sig[c_i], -0.9, 0.9))
                row["snap_microprice_dev_bp"] = float(base_sig[c_i] * 2.0)
                row["snap_spread_bp"] = 2.0 * hs_bp
                row["snap_flow_signed_15s"] = float(np.clip(0.4 * base_sig[c_i], -0.9, 0.9))
                row["snap_flow_signed_60s"] = float(np.clip(0.3 * base_sig[c_i], -0.9, 0.9))
                row["snap_flow_signed_300s"] = float(np.clip(0.2 * base_sig[c_i], -0.9, 0.9))
                row["dist_to_limit_up_bp"] = 850.0
                row["dist_to_limit_down_bp"] = 850.0
                row["ret_1m_bp"] = float(rng.normal(0.0, 15.0))
                row["ret_3m_bp"] = float(rng.normal(0.0, 20.0))
                row["ret_5m_bp"] = float(rng.normal(0.0, 25.0))
                row["ret_15m_bp"] = float(rng.normal(0.0, 30.0))
                row["ret_from_open_bp"] = float(rng.normal(0.0, 40.0))
                row["vwap_dev_1m_bp"] = float(rng.normal(0.0, 8.0))
                row["auc_0915_0920_virtual_drift_bp"] = float(rng.normal(0.0, 10.0))
                row["auc_0920_0925_irrevocable_drift_bp"] = float(rng.normal(0.0, 10.0))
                row["auc_two_seg_divergence_bp"] = float(rng.normal(0.0, 10.0))
                row["auc_0925_unmatched_imbalance_ratio"] = float(rng.normal(0.0, 0.3))
                row["etf_159_broad_rclock_lead_15s_bp"] = float(rng.normal(0.0, 5.0))
                row["etf_159_broad_rclock_lead_60s_bp"] = float(rng.normal(0.0, 8.0))
                row["etf_159_sector_rclock_lead_60s_bp"] = float(rng.normal(0.0, 8.0))

                row["entry_1m_vwap"] = mid0
                row["entry_1m_volume"] = 50_000.0
                row["entry_next_snap_bid1"] = pb1
                row["entry_next_snap_ask1"] = pa1
                row["entry_buy_sweep_extra_bp"] = 1.5
                row["entry_sell_sweep_extra_bp"] = 1.5

                for h_i in range(6):
                    ex_mid = mid0 * (1.0 + ret_bp * 1e-4)
                    ex_b = max(0.5, ex_mid - hs_px)
                    ex_a = ex_b + 2.0 * hs_px
                    row["exit_bid1"][h_i] = ex_b
                    row["exit_ask1"][h_i] = ex_a
                    row["exit_vwap_1m"][h_i] = ex_mid
                    row["exit_vol_1m"][h_i] = 50_000.0
                    row["exit_next_bid1"][h_i] = ex_b
                    row["exit_next_ask1"][h_i] = ex_a
                    row["exit_next_buy_sweep_extra_bp"][h_i] = 1.5
                    row["exit_next_sell_sweep_extra_bp"][h_i] = 1.5
                row["close_1456_bid1"] = pb1
                row["close_1456_ask1"] = pa1
                row["close_1456_next_bid1"] = pb1
                row["close_1456_next_ask1"] = pa1
                r_ptr += 1

                l2 = l2_rec[l2_ptr]
                l2["decision_at_ns"] = t_dec
                l2["max_l2_available_at_ns"] = t_dec - SECOND_NS
                l2["code_idx"] = c_i
                l2["slot_id"] = s_id
                l2["valid_mask"] = 1
                l2["l2_pre60s_parent_order_net_buy_ratio"] = float(l2_sig[c_i])
                l2["l2_pre60s_parent_order_concentration_top5"] = float(abs(l2_sig[c_i]))
                l2["l2_pre60s_cancel_age_lt1s_limit_spoof_share"] = float(np.clip(0.05 + 0.02 * rng.normal(), 0.0, 1.0))
                l2["l2_pre60s_cancel_age_gt10s_collapse_asym"] = float(rng.normal(0.0, 0.2))
                l2["l2_pre60s_active_sweep_minus_passive_asym"] = float(l2_sig[c_i] * 0.5)
                l2_ptr += 1

        # 附加唤醒行 (trigger_kind=1, decision_at=09:36:30, slot_id=1)
        t_wake = DECISION_CUTOFFS_NS_V2[1] + 90 * SECOND_NS
        for c_i in range(0, n_stocks, 2):
            mid0 = float(base_pxs[c_i])
            hs_bp = 4.0 if boards[c_i] == 2 else 6.0
            hs_px = mid0 * hs_bp * 1e-4
            pb1, pa1 = mid0 - hs_px, mid0 + hs_px
            w_sig = 1.6 if (c_i % 4 == 0) else -1.6
            ret_bp = mkt_drift_bp * betas[c_i] + 30.0 * w_sig + float(rng.normal(0.0, 20.0))

            row = rec[r_ptr]
            row["decision_at_ns"] = t_wake
            row["max_feature_available_at_ns"] = t_wake - SECOND_NS
            row["entry_next_snap_avail_ns"] = t_wake + 3 * SECOND_NS
            row["code_idx"] = c_i
            row["market_board"] = boards[c_i]
            row["trigger_kind"] = 1
            row["slot_id"] = 1
            row["state_flags"] = FLAG_BOOK_VALID
            row["pre_bid1"] = pb1
            row["pre_ask1"] = pa1
            row["turnover_1m_rmb"] = 1_200_000.0
            row["turnover_3m_rmb"] = 3_500_000.0
            row["last_price"] = mid0
            row["snap_l1_imb"] = float(np.clip(0.4 * w_sig, -0.8, 0.8))
            row["snap_l3_imb"] = float(np.clip(0.45 * w_sig, -0.8, 0.8))
            row["snap_l5_imb"] = float(np.clip(0.45 * w_sig, -0.8, 0.8))
            row["snap_l10_imb"] = float(np.clip(0.5 * w_sig, -0.85, 0.85))
            row["snap_book_slope_buy"] = 0.25
            row["snap_book_slope_sell"] = 0.25
            row["snap_total_qty_overhang"] = float(np.clip(0.3 * w_sig, -0.8, 0.8))
            row["snap_microprice_dev_bp"] = float(w_sig * 2.0)
            row["snap_spread_bp"] = 2.0 * hs_bp
            # 一半唤醒满足同号流确认，一半反号用于测试 U2 过滤
            row["snap_flow_signed_15s"] = float(0.4 * w_sig) if (c_i < n_stocks // 2) else float(-0.4 * w_sig)
            row["snap_flow_signed_60s"] = float(0.3 * w_sig)
            row["snap_flow_signed_300s"] = float(0.2 * w_sig)
            row["dist_to_limit_up_bp"] = 800.0
            row["dist_to_limit_down_bp"] = 800.0
            row["ret_1m_bp"] = float(w_sig * 10.0)
            row["ret_3m_bp"] = float(w_sig * 15.0)
            row["ret_5m_bp"] = float(w_sig * 18.0)
            row["ret_15m_bp"] = float(w_sig * 20.0)
            row["ret_from_open_bp"] = float(w_sig * 25.0)
            row["vwap_dev_1m_bp"] = float(w_sig * 5.0)
            row["auc_0915_0920_virtual_drift_bp"] = 0.0
            row["auc_0920_0925_irrevocable_drift_bp"] = 0.0
            row["auc_two_seg_divergence_bp"] = 0.0
            row["auc_0925_unmatched_imbalance_ratio"] = 0.0
            row["etf_159_broad_rclock_lead_15s_bp"] = 0.0
            row["etf_159_broad_rclock_lead_60s_bp"] = 0.0
            row["etf_159_sector_rclock_lead_60s_bp"] = 0.0
            row["entry_1m_vwap"] = mid0
            row["entry_1m_volume"] = 40_000.0
            row["entry_next_snap_bid1"] = pb1
            row["entry_next_snap_ask1"] = pa1
            row["entry_buy_sweep_extra_bp"] = 1.5
            row["entry_sell_sweep_extra_bp"] = 1.5
            for h_i in range(6):
                ex_mid = mid0 * (1.0 + ret_bp * 1e-4)
                ex_b = max(0.5, ex_mid - hs_px)
                ex_a = ex_b + 2.0 * hs_px
                row["exit_bid1"][h_i] = ex_b
                row["exit_ask1"][h_i] = ex_a
                row["exit_vwap_1m"][h_i] = ex_mid
                row["exit_vol_1m"][h_i] = 40_000.0
                row["exit_next_bid1"][h_i] = ex_b
                row["exit_next_ask1"][h_i] = ex_a
                row["exit_next_buy_sweep_extra_bp"][h_i] = 1.5
                row["exit_next_sell_sweep_extra_bp"][h_i] = 1.5
            row["close_1456_bid1"] = pb1
            row["close_1456_ask1"] = pa1
            row["close_1456_next_bid1"] = pb1
            row["close_1456_next_ask1"] = pa1
            r_ptr += 1

        p1_tbl = binary_to_panel_v2_table(d, codes, rec.tobytes())
        l2_tbl = binary_to_cutoff_l2_table(d, codes, l2_rec.tobytes())
        pq.write_table(p1_tbl, panel_root / "panel_v2" / f"{d}.parquet", write_statistics=True)
        pq.write_table(l2_tbl, panel_root / "cutoff_l2" / f"{d}.parquet", write_statistics=True)

    pq.write_table(pa.table(dp_rows), bridge_root / "daily_priors.parquet", write_statistics=True)
    pq.write_table(pa.table(ref_rows), panel_root / "daily_ref.parquet", write_statistics=True)
    return panel_root, bridge_root


# =============================================================================
# 1. 冻结三文件 SHA-256、AST 零裸读 Parquet 与真实规格卡/桥接契约静态校验
# =============================================================================

def test_01_frozen_sha256_zero_ast_raw_parquet_and_real_specs() -> None:
    assert eval_kernel_sha256() == EXPECTED_V2_KERNEL_SHA256
    assert file_sha256(Path(dev_catalog.__file__).resolve()) == EXPECTED_V2_DEV_CATALOG_SHA256
    assert file_sha256(Path(wave_spec_schema.__file__).resolve()) == EXPECTED_V2_WAVE_SPEC_SHA256

    wave2_dir = Path(__file__).resolve().parent.parent
    fixture_dir = Path(dev_catalog.__file__).resolve().parent
    track_b_dir = wave2_dir.parent / "t0_track_b"
    cli_file = Path(wave2_cli.__file__).resolve()

    assert scan_ast_raw_parquet_violations(fixture_dir) == []
    assert scan_ast_raw_parquet_violations(track_b_dir) == []
    assert scan_ast_raw_parquet_violations(wave2_dir) == []
    assert scan_source_for_raw_parquet_violations(cli_file.read_text(encoding="utf-8"), rel_path=cli_file.name) == []

    if REAL_SPEC_PATH.is_file() and REAL_BRIDGE_CONTRACT_PATH.is_file() and REAL_BOOK_JSON_PATH.is_file():
        spec, book_depth, summary = verify_wave2_frozen_contracts(
            REAL_SPEC_PATH, REAL_BRIDGE_CONTRACT_PATH, REAL_BOOK_JSON_PATH, extra_ast_scan_paths=(cli_file,),
        )
        assert spec.market == "XSHE"
        assert set(spec.boards) == {"00", "300"}
        assert summary["book_json_sha256"] == EXPECTED_BOOK_SHA256
        assert summary["ast_raw_parquet_violations"] == 0
        assert summary["bridge_contract"]["verified"] is True
        assert book_depth.lookup_bp("00", DECISION_CUTOFFS_NS_V2[1], "buy") >= 0.0


# =============================================================================
# 2. 桥接契约逐字段校验、漂移拦截与 DevSealedCatalog 越界日期物理阻断
# =============================================================================

def test_02_bridge_contract_validation_and_blind_date_rejection(tmp_path: Path) -> None:
    good_p = tmp_path / "good_bridge.json"
    good_doc = _make_sample_bridge_contract_doc()
    good_p.write_text(json.dumps(good_doc), encoding="utf-8")
    res = validate_bridge_contract(good_p)
    assert res["verified"] is True
    assert res["daily_prior_column_count"] == 11
    assert res["minute_stock_column_count"] == 7
    assert res["minute_futures_column_count"] == 1

    # 篡改任一列或越界日期必须硬失败
    bad_col = _make_sample_bridge_contract_doc()
    bad_col["minute_features_table"]["stock_bar_columns_float32"][0] = "wrong_col"
    bad_p = tmp_path / "bad_col.json"
    bad_p.write_text(json.dumps(bad_col), encoding="utf-8")
    with pytest.raises(ValueError):
        validate_bridge_contract(bad_p)

    # 构造含 >2025-09-30 盲测期日期的 daily_priors，必须被 DevSealedCatalog 硬阻断
    b_root = tmp_path / "blind_bridge"
    (b_root / "minute_features").mkdir(parents=True)
    bad_dp = pa.table({
        "date": ["2025-10-08"],
        "code": ["000001"],
        **{c: [1.0] for c in BRIDGE_DAILY_PRIOR_ALL_COLS},
    })
    pq.write_table(bad_dp, b_root / "daily_priors.parquet", write_statistics=True)
    reader = TrackCBridgeReader(b_root)
    with pytest.raises(CatalogBoundaryError):
        reader.load_daily_priors()

    # 构造违约期指 +5s 延迟的 minute_features（fut_avail_ns == bar_end_ns），必须抛 CausalLeakageError
    bad_mf = pa.table({
        "date": ["2024-07-01"],
        "code": ["000001"],
        "minute_idx": np.array([0], dtype=np.uint8),
        "bar_end_ns": np.array([UNLOCK_093100_NS], dtype=np.int64),
        "fut_avail_ns": np.array([UNLOCK_093100_NS + 2 * SECOND_NS], dtype=np.int64),  # < +5s!
        **{c: np.array([1.0], dtype=np.float32) for c in BRIDGE_MINUTE_STOCK_COLS},
        **{c: np.array([2.0], dtype=np.float32) for c in BRIDGE_MINUTE_FUTURES_COLS},
    })
    pq.write_table(bad_mf, b_root / "minute_features" / "2024-07-01.parquet", write_statistics=True)
    with pytest.raises(CausalLeakageError):
        reader.load_minute_features_day("2024-07-01")


# =============================================================================
# 3. 桥接 5 个关键解锁时刻 (09:25:03 / 09:31:00 / 09:34:59 / 09:35:00 / 09:35:06) 因果掩码精确断言
# =============================================================================

def test_03_bridge_unlock_clocks_exact_causal_masking() -> None:
    day = "2024-07-01"
    codes = ["000001"]
    dp_vals = np.arange(1, len(BRIDGE_DAILY_PRIOR_ALL_COLS) + 1, dtype=np.float32)[None, :]
    # 设 beta_20d_mkt = 1.25
    dp_vals[0, BRIDGE_DAILY_PRIOR_ALL_COLS.index("beta_20d_mkt")] = 1.25
    dp_day = ({"000001": 0}, dp_vals)

    # 构造 minute_idx=0..4 (09:31:00 .. 09:35:00), fut_avail_ns = bar_end_ns + 5s
    rng = np.random.default_rng(1)
    mf_tbl = _make_minute_table(day, codes, [0, 1, 2, 3, 4], rng)

    t_092503 = UNLOCK_092503_NS                         # 09:25:03
    t_093100 = UNLOCK_093100_NS                         # 09:31:00
    t_093459 = UNLOCK_093500_NS - SECOND_NS             # 09:34:59
    t_093500 = UNLOCK_093500_NS                         # 09:35:00
    t_093506 = UNLOCK_093500_NS + 6 * SECOND_NS         # 09:35:06

    dec_ns = np.array([t_092503, t_093100, t_093459, t_093500, t_093506], dtype=np.int64)
    init_avail = np.array([t_092503 - SECOND_NS, t_093100 - SECOND_NS, t_093459 - SECOND_NS, t_093500 - SECOND_NS, t_093506 - SECOND_NS], dtype=np.int64)
    row_inv = np.zeros(5, dtype=np.int32)

    bridge_X, beta_out, avail_out, _ = align_bridge_day_causal(
        day=day,
        unique_codes=codes,
        row_code_inv=row_inv,
        decision_at_ns=dec_ns,
        avail_ns=init_avail,
        daily_priors_day=dp_day,
        minute_table=mf_tbl,
    )

    assert np.all(avail_out <= dec_ns)
    assert np.allclose(beta_out, 1.25)

    def _col(name: str) -> np.ndarray:
        return bridge_X[:, TRACK_C_BRIDGE_CANDIDATE_COLS.index(name)]

    # 1) le_prev_day_0ns & ge_092503 在 09:25:03 及之后全部解锁
    assert np.all(np.isfinite(_col("trait20d_szse344_quantile_mean")))
    assert np.all(np.isfinite(_col("g2_28col_auction_imbalance_orth_prior")))

    # 2) ge_093100 (overnight_gap_barra_resid_bp): 09:25:03 必须为 NaN，09:31:00 起解锁
    gap_col = _col("overnight_gap_barra_resid_bp")
    assert np.isnan(gap_col[0])
    assert np.all(np.isfinite(gap_col[1:]))

    # 3) ge_093500 (SZSE344 & G2 tplusone): 09:25:03, 09:31:00, 09:34:59 必须硬屏蔽为 NaN / 0.0；09:35:00 及 09:35:06 解锁
    for col_0935 in (
        "g2_28col_tplusone_gainmass_overhang",
        "szse344_dir_taker_sweep_minus_maker_prior",
        "szse344_dir_cancel_phase_impact_prior",
        "surprise_szse344_vs_trait20d",
        "morning_szse344_prior_score_raw",
    ):
        v = _col(col_0935)
        assert np.all(np.isnan(v[:3])), f"{col_0935} 在 <09:35:00 发生泄漏"
        assert np.all(np.isfinite(v[3:])), f"{col_0935} 在 >=09:35:00 未解锁"
    decayed = _col("morning_szse344_prior_score_decayed")
    assert np.all(decayed[:3] == 0.0)
    assert decayed[3] > 0.0 and decayed[4] > 0.0 and decayed[4] <= decayed[3]

    # 4) 个股分钟列 bar_end_ns <= decision_at_ns:
    #    09:25:03 -> NaN; 09:31:00 -> m=0 (~10); 09:34:59 -> m=3 (~40); 09:35:00 -> m=4 (~50); 09:35:06 -> m=4 (~50)
    sb = _col("post_open_path_barra_resid_bp")
    assert np.isnan(sb[0])
    assert abs(sb[1] - 10.0) < 1.0   # m=0
    assert abs(sb[2] - 40.0) < 1.0   # m=3 (09:34 bar, NOT 09:35!)
    assert abs(sb[3] - 50.0) < 1.0   # m=4 (09:35 bar)
    assert abs(sb[4] - 50.0) < 1.0   # m=4

    # 5) 期指延迟列 fut_avail_ns (= bar_end_ns + 5s) <= decision_at_ns:
    #    09:25:03 -> NaN; 09:31:00 -> NaN (09:31:05 未到!); 09:34:59 -> m=3 (~400); 09:35:00 -> 仍为 m=3 (~400, 09:35:05 未到!);
    #    09:35:06 -> 解锁 m=4 (~500, 09:35:05 <= 09:35:06)!
    fb = _col("fut_ic_im_beta_matched_lead_3m_plus5s_bp")
    assert np.isnan(fb[0])
    assert np.isnan(fb[1])
    assert abs(fb[2] - 400.0) < 2.0
    assert abs(fb[3] - 400.0) < 2.0
    assert abs(fb[4] - 500.0) < 2.0

    # 6) avail_out 精确性：09:35:00 行不得被 09:35:05 期指推高，09:35:06 行精确更新至 >= 09:35:05
    assert avail_out[0] == UNLOCK_092503_NS
    assert avail_out[1] == UNLOCK_093100_NS
    assert avail_out[2] <= t_093459
    assert avail_out[3] == UNLOCK_093500_NS
    assert avail_out[4] == UNLOCK_093500_NS + 5 * SECOND_NS


# =============================================================================
# 4. 双底座+桥接 assert_causal_invariance 未来截断/扰动不变与 1-tick 投毒负控自检
# =============================================================================

def test_04_wave2_causal_invariance_and_1tick_poison_negative_control(tmp_path: Path) -> None:
    days = ["2024-07-01", "2024-07-02"]
    panel_root, bridge_root = _build_synthetic_local_world(tmp_path, days=days, n_stocks=10, seed=11)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    reader = TrackCBridgeReader(bridge_root, catalog=cat)
    dp_idx = reader.load_daily_priors(wanted_days=days)

    p1_by_d = {d: cat.read_parquet(panel_root / "panel_v2" / f"{d}.parquet", partition_date=d, date_col="date") for d in days}
    p2_by_d = {d: cat.read_parquet(panel_root / "cutoff_l2" / f"{d}.parquet", partition_date=d, date_col="date") for d in days}
    mf_by_d = {d: reader.load_minute_features_day(d) for d in days}
    codes = sorted({str(c) for c in p1_by_d[days[0]].column("code").to_pylist()})
    code_to_j = {c: i for i, c in enumerate(codes)}

    proof = run_wave2_causal_invariance_proof(
        probe_days=days,
        panel_by_day=p1_by_d,
        l2_by_day=p2_by_d,
        daily_priors_by_day={d: dp_idx.by_day.get(d) for d in days},
        minute_by_day=mf_by_d,
        code_to_j=code_to_j,
    )
    assert proof["all_passed"] is True
    assert proof["max_abs_diff_truncation"] == 0.0
    assert proof["max_abs_diff_perturbation"] == 0.0
    assert proof["all_poison_1tick_negative_controls_caught"] is True
    assert_zero_security_codes(proof)

    # 显式验证故意偷看 1 tick 未来桥接值的预测器必抛 CausalLeakageError
    ts = np.array([UNLOCK_093100_NS, UNLOCK_093500_NS, UNLOCK_093500_NS + SECOND_NS], dtype=np.int64)
    vals = np.array([1.0, 2.0, 3.0], dtype=np.float64)
    m_data = {"available_at_ns": ts, "v": vals}

    def _leaky_pred(d_in: dict[str, np.ndarray], cut_ns: int) -> np.ndarray:
        return np.array([float(np.sum(d_in["v"]))], dtype=np.float64)

    with pytest.raises(CausalLeakageError):
        assert_causal_invariance(_leaky_pred, m_data, int(UNLOCK_093500_NS), time_col="available_at_ns", value_cols=["v"])


# =============================================================================
# 5. U1 causal_next_snap_taker 无双扣与逐日整户/分侧净收益加和守恒（零证券代码）
# =============================================================================

def test_05_u1_next_snap_taker_and_daily_side_conservation() -> None:
    book = BookDepthTable.from_mapping({"00": {"09:35": 40.0}, "300": {"09:35": 50.0}})
    t_dec = DECISION_CUTOFFS_NS_V2[1]
    t_ex = exit_decision_ns_v2(t_dec, 1)  # 5m
    oof_dates = ("2024-07-01", "2024-07-02")

    ev_buy = SignalEvent(
        date="2024-07-01", code="000001", side="buy", score=30.0,
        max_feature_available_at_ns=t_dec - SECOND_NS, decision_at_ns=t_dec,
        exec_window_start_ns=t_dec + 1, exec_window_end_ns=t_dec + 60 * SECOND_NS,
        exit_decision_at_ns=t_ex,
        pre_bid1=9.99, pre_ask1=10.00, prior_20d_3m_turnover_median_rmb=5_000_000.0,
        pre_halted=False, board="00",
        exit_bid1=10.08, exit_ask1=10.09, exit_halted=False,
        next_snap_avail_ns=t_dec + 3 * SECOND_NS,
        next_snap_bid1=9.99, next_snap_ask1=10.00, next_snap_locked=False,
        entry_book_sweep_extra_bp=2.5, exit_book_sweep_extra_bp=1.5,
    )
    ev_sell = SignalEvent(
        date="2024-07-01", code="300750", side="sell", score=25.0,
        max_feature_available_at_ns=t_dec - SECOND_NS, decision_at_ns=t_dec,
        exec_window_start_ns=t_dec + 1, exec_window_end_ns=t_dec + 60 * SECOND_NS,
        exit_decision_at_ns=t_ex,
        pre_bid1=20.00, pre_ask1=20.02, prior_20d_3m_turnover_median_rmb=5_000_000.0,
        pre_halted=False, board="300",
        exit_bid1=19.89, exit_ask1=19.90, exit_halted=False,
        next_snap_avail_ns=t_dec + 3 * SECOND_NS,
        next_snap_bid1=20.00, next_snap_ask1=20.02, next_snap_locked=False,
        entry_book_sweep_extra_bp=3.0, exit_book_sweep_extra_bp=2.0,
    )
    ev_locked = SignalEvent(
        date="2024-07-02", code="000002", side="buy", score=40.0,
        max_feature_available_at_ns=t_dec - SECOND_NS, decision_at_ns=t_dec,
        exec_window_start_ns=t_dec + 1, exec_window_end_ns=t_dec + 60 * SECOND_NS,
        exit_decision_at_ns=t_ex,
        pre_bid1=10.00, pre_ask1=10.01, prior_20d_3m_turnover_median_rmb=5_000_000.0,
        pre_halted=False, board="00",
        exit_bid1=10.05, exit_ask1=10.06, exit_halted=False,
        next_snap_avail_ns=t_dec + 3 * SECOND_NS,
        next_snap_bid1=0.0, next_snap_ask1=0.0, next_snap_locked=True,
        entry_book_sweep_extra_bp=0.0, exit_book_sweep_extra_bp=0.0,
    )

    rep = _evaluate_dual_with_exact_next_snap(
        events_standard=[ev_buy, ev_sell, ev_locked],
        events_next_snap=[ev_buy, ev_sell, ev_locked],
        oof_dates=oof_dates,
        book_depth=book,
        position_mode="stage3_100k_compromise",
    )
    assert rep.causal_next_snap_taker is not None
    assert rep.causal_next_snap_taker.filled_trades == 2
    assert rep.causal_next_snap_taker.blocked_entry_lock_count == 1

    series = extract_daily_account_and_side_series(
        events_next_snap=[ev_buy, ev_sell, ev_locked],
        full_report=rep,
        book_depth=book,
    )
    assert series["n_days"] == 2
    assert series["side_sum_conservation_max_err_bp"] < 1e-10
    # 校验无 BookDepthTable (40bp/50bp) 双扣：买单净赚 = 80 - 6.8 - 4.0 = 69.2 bp（10万票面 -> 整户 +0.0692 bp）
    assert abs(series["buy_daily_trade_net_bp"][0] - (80.0 - FEE_BP - 4.0)) < 1e-6
    assert_zero_security_codes(series)


# =============================================================================
# 6. U2 零 SQL 盘口确认唤醒双门禁（同向流+对侧深度有界）与网格保留
# =============================================================================

def test_06_u2_l10_confirmed_wakeup_dual_gate() -> None:
    # 7 行：0=网格(全放行), 1=买向全确认唤醒(通过买), 2=卖向全确认唤醒(通过卖),
    #      3=失衡与15s流反号唤醒(双拒), 4=对侧十档深度枯竭唤醒(双拒),
    #      5=事前扫单冲击超界唤醒(双拒), 6=高价薄盘口 prior_liq < 200k 唤醒(即使斜率达标亦双拒)
    is_grid = np.array([True, False, False, False, False, False, False])
    base_ok = np.ones(7, dtype=bool)
    spread = np.full(7, 10.0)
    cap = np.full(7, 35.0)
    l10 = np.array([-0.5, +0.45, -0.45, +0.45, +0.98, +0.45, +0.45])
    f15 = np.array([+0.5, +0.35, -0.35, -0.35, +0.35, +0.35, +0.35])
    sb = np.array([0.2, 0.2, 0.2, 0.2, 0.2, 0.2, 0.05])
    ss = np.array([0.2, 0.2, 0.2, 0.2, 0.001, 0.2, 0.05])
    dup = np.full(7, 500.0)
    ddn = np.full(7, 500.0)
    sw_b = np.array([2.0, 3.0, 3.0, 3.0, 3.0, 25.0, 3.0])  # row 5 > 0.5*35=17.5
    sw_s = np.array([2.0, 3.0, 3.0, 3.0, 3.0, 25.0, 3.0])
    prior_liq = np.array([150_000.0, 500_000.0, 500_000.0, 500_000.0, 500_000.0, 500_000.0, 150_000.0])

    allow_b, allow_s, stats = compute_u2_wakeup_side_mask(
        is_grid=is_grid, base_valid_mask=base_ok, spread_bp=spread, max_spread_cap=cap,
        snap_l10_imb=l10, snap_flow_signed_15s=f15,
        snap_book_slope_buy=sb, snap_book_slope_sell=ss,
        dist_to_limit_up_bp=dup, dist_to_limit_down_bp=ddn,
        ex_ante_entry_sweep_buy_bp=sw_b, ex_ante_entry_sweep_sell_bp=sw_s,
        prior_liq_rmb=prior_liq,
    )
    assert U2_MIN_PRIOR_LIQ_RMB == 200_000.0
    assert allow_b.tolist() == [True, True, False, False, False, False, False]
    assert allow_s.tolist() == [True, False, True, False, False, False, False]
    assert stats["total_wakeup_eligible_rows"] == 6
    assert stats["u2_confirmed_wakeup_any_rows"] == 2
    assert stats["u2_rejected_wakeup_rows"] == 4
    assert stats["u2_rejected_thin_prior_liq_rows"] == 1


# =============================================================================
# 7. U3 PAVA 台阶块 Newey-West HAC 95% LCB（高噪分箱截断、稳健尾箱保留、跨折零泄漏）
# =============================================================================

def test_07_u3_pava_block_hac_lcb_truncation_and_causality() -> None:
    rng = np.random.default_rng(42)
    n_days = 40
    # 构造 3 组明确分层分数：
    # - 组 0 (score ~ -2.0): 稳健强负收益 (日均 -0.80, 小噪声) -> z_LCB < 0
    # - 组 1 (score ~  0.0): 高噪弱正收益 (均值 +0.15, 日间剧烈震荡 std=1.5) -> LCB 截断至 0.0!
    # - 组 2 (score ~ +2.0): 稳健强正收益 (日均 +0.90, 小噪声) -> z_LCB > 0
    hs_list, hy_list, hd_list = [], [], []
    for d in range(n_days):
        # 每 4 日一换向的强正自相关高噪体制（日均 +0.15，但持续体制漂移令 Newey-West HAC SE 远高于均值的 1/1.645）
        day_shock_mid = 2.4 if ((d // 4) % 2 == 0) else -2.1
        for _ in range(15):
            hs_list.append(-2.0 + rng.normal(0.0, 0.05))
            hy_list.append(-0.80 + rng.normal(0.0, 0.05))
            hd_list.append(d)

            hs_list.append(0.0 + rng.normal(0.0, 0.05))
            hy_list.append(day_shock_mid + rng.normal(0.0, 0.05))
            hd_list.append(d)

            hs_list.append(+2.0 + rng.normal(0.0, 0.05))
            hy_list.append(+0.90 + rng.normal(0.0, 0.05))
            hd_list.append(d)

    model = fit_pava_block_hac_lcb(
        hist_scores=np.asarray(hs_list),
        hist_y_std=np.asarray(hy_list),
        hist_day_idx=np.asarray(hd_list),
        n_bins=12,
        min_history=100,
        min_block_days=5,
        hac_lag=5,
    )
    z_lcb = model.predict_lcb(np.array([-2.0, 0.0, +2.0]))
    z_pt = model.predict_point(np.array([-2.0, 0.0, +2.0]))

    assert z_pt[0] < -0.5 and z_lcb[0] < -0.5 and abs(z_lcb[0]) <= abs(z_pt[0]) + 1e-12
    assert z_pt[1] > 0.05 and z_lcb[1] == 0.0  # 高噪中间箱被 Newey-West 95% LCB 精确截断为 0!
    assert z_pt[2] > 0.5 and z_lcb[2] > 0.5 and z_lcb[2] <= z_pt[2] + 1e-12

    # 校验单块历史交易日数不足 min_block_days=5 时必须 fail-closed 截断为 0
    m_few = fit_pava_block_hac_lcb(
        hist_scores=np.linspace(-1.0, 1.0, 300),
        hist_y_std=np.full(300, 1.0),
        hist_day_idx=np.repeat(np.array([0, 1, 2]), 100),  # 仅 3 个交易日 < 5
        n_bins=5, min_history=100, min_block_days=5,
    )
    assert np.all(m_few.predict_lcb(np.array([-1.0, 0.0, 1.0])) == 0.0)

    # 校验 calibrate_monthly_fold_pava_lcb 对未来折及跨折未成熟 F5 行 0 泄漏
    n_tot = len(hs_list) + 60
    d_all = np.concatenate([np.asarray(hd_list, dtype=np.int16), np.full(60, 45, dtype=np.int16)])
    m_all = d_all.astype(np.int32).copy()
    # 将最后 3 天历史行标为跨折未成熟 (maturity=50 >= fd=45)
    unmatured = d_all >= 37
    m_all[unmatured] = 50
    s_all = np.concatenate([np.asarray(hs_list), np.linspace(-2.0, 2.0, 60)])
    y_all = np.concatenate([np.asarray(hy_list), np.zeros(60)])
    y_poison = y_all.copy()
    y_poison[unmatured] = -99999.0  # 投毒未成熟行与测试行

    c1, _, _ = calibrate_monthly_fold_pava_lcb(
        day_idx=d_all, maturity_day_idx=m_all, is_grid=np.ones(n_tot, dtype=bool),
        raw_score=s_all, has_true_oof=np.ones(n_tot, dtype=bool), y_std=y_all,
        fold_first_day_indices={"2024-07": 45}, fold_te_indices={"2024-07": np.arange(len(hs_list), n_tot)},
        n_bins=12, min_history=100, min_block_days=5,
    )
    c2, _, _ = calibrate_monthly_fold_pava_lcb(
        day_idx=d_all, maturity_day_idx=m_all, is_grid=np.ones(n_tot, dtype=bool),
        raw_score=s_all, has_true_oof=np.ones(n_tot, dtype=bool), y_std=y_poison,
        fold_first_day_indices={"2024-07": 45}, fold_te_indices={"2024-07": np.arange(len(hs_list), n_tot)},
        n_bins=12, min_history=100, min_block_days=5,
    )
    assert np.array_equal(c1, c2)


# =============================================================================
# 8. U3 双端闭环事前成本表（<first_day_k 隔离 + 1分钱 Tick 地板 + 零改 restore_stock_net_edge_bp）
# =============================================================================

def test_08_u3_ex_ante_roundtrip_cost_and_tick_floor() -> None:
    book = BookDepthTable.from_mapping({"00": {"09:35": 3.0}, "300": {"09:35": 5.0}})
    n_hist = 60
    n_fut = 20
    n = n_hist + n_fut
    d_idx = np.concatenate([np.arange(n_hist, dtype=np.int16) % 10, np.full(n_fut, 12, dtype=np.int16)])
    m_idx = d_idx.astype(np.int32).copy()
    board = np.full(n, 2, dtype=np.uint8)  # 00 主板
    slot = np.ones(n, dtype=np.uint8)
    valid = np.ones(n, dtype=bool)
    en_b_sw = np.concatenate([np.full(n_hist, 2.5), np.full(n_fut, 999.0)])  # 未来投毒 999
    en_s_sw = np.concatenate([np.full(n_hist, 3.5), np.full(n_fut, 999.0)])
    ex_b1 = np.concatenate([np.full(n_hist, 9.99), np.full(n_fut, 1.0)])
    ex_a1 = np.concatenate([np.full(n_hist, 10.01), np.full(n_fut, 9.0)])  # 历史半价差精确为 10 bp
    ex_b_sw = np.concatenate([np.full(n_hist, 4.0), np.full(n_fut, 999.0)])
    ex_s_sw = np.concatenate([np.full(n_hist, 5.0), np.full(n_fut, 999.0)])

    ct = compute_ex_ante_roundtrip_cost_tables(
        day_idx=d_idx, mat_day_both=m_idx, market_board=board, slot_id=slot, base_valid_mask=valid,
        entry_next_buy_locked=np.zeros(n, dtype=bool), entry_next_sell_locked=np.zeros(n, dtype=bool),
        entry_buy_sweep_extra_bp=en_b_sw, entry_sell_sweep_extra_bp=en_s_sw,
        exit_next_bid1=ex_b1, exit_next_ask1=ex_a1,
        exit_next_buy_locked=np.zeros(n, dtype=bool), exit_next_sell_locked=np.zeros(n, dtype=bool),
        exit_next_buy_sweep_extra_bp=ex_b_sw, exit_next_sell_sweep_extra_bp=ex_s_sw,
        horizon_idx=1, book_depth=book, fold_first_day_indices=[12], n_slots=18, min_obs=20,
    )[12]

    assert abs(ct["entry_sweep_buy_bp"][2, 1] - 2.5) < 1e-10
    assert abs(ct["entry_sweep_sell_bp"][2, 1] - 3.5) < 1e-10
    assert abs(ct["exit_half_spread_bp"][2, 1] - 10.0) < 1e-6
    # 买单平仓走卖出扫单 (exit_next_sell_sweep_extra_bp=5.0)，卖单平仓走买入扫单 (4.0)
    assert abs(ct["exit_sweep_buy_bp"][2, 1] - 5.0) < 1e-10
    assert abs(ct["exit_sweep_sell_bp"][2, 1] - 4.0) < 1e-10

    # 验证低价股 2.00 元的 1 分钱 Tick 地板 (50.0 / 2.00 = 25.0 bp > 10.0 bp) 通过 frozen restore_stock_net_edge_bp 生效
    pre_mid = np.array([2.0, 20.0, 20.0, 20.0, 20.0])
    tick_floor = 50.0 / pre_mid
    hs_in = np.maximum(5.0, tick_floor) + ct["entry_sweep_buy_bp"][2, 1]
    ex_out = np.maximum(ct["exit_half_spread_bp"][2, 1], tick_floor) + ct["exit_sweep_buy_bp"][2, 1]
    vol = np.array([50.0, 55.0, 60.0, 65.0, 70.0])
    z = np.full(5, 1.0)
    net = restore_stock_net_edge_bp(z, vol, np.full(5, "s", dtype=object), fee_bp=FEE_BP, half_spread_bp=hs_in, extra_depth_bp=ex_out)
    # 2 元股总双端成本 = 6.8 + (25+2.5) + (25+5.0) = 64.3 bp -> 50 - 64.3 = -14.3 bp (<0 被拦截!)
    assert abs(net[0] - (50.0 - FEE_BP - 27.5 - 30.0)) < 1e-9
    assert net[0] < 0.0
    # 20 元股总双端成本 = 6.8 + (5+2.5) + (10+5.0) = 29.3 bp -> 55 - 29.3 = +25.7 bp (>0 放行!)
    assert abs(net[1] - (55.0 - FEE_BP - 7.5 - 15.0)) < 1e-9
    assert net[1] > 0.0


# =============================================================================
# 9. U4 离散 10 万票面预裁剪进冻结 Stage3 后的真实多空 20d-Beta 对冲守恒 + 普涨日免疫验证
# =============================================================================

def test_09_u4_discrete_beta_pairing_and_stage3_bull_rally_hedge() -> None:
    days = ["2024-07-01", "2024-07-02"]
    codes = ["000001", "000002", "000003", "000004", "000005", "000006"]
    t1 = DECISION_CUTOFFS_NS_V2[1]       # 09:35:00
    t2 = DECISION_CUTOFFS_NS_V2[1] + 120 * SECOND_NS  # 09:37:00 (仍在 09:35+5m=09:40 在途锁内!)
    t3 = DECISION_CUTOFFS_NS_V2[2]       # 09:40:00 (仅卖单无买单，应整截点拒放!)
    t_ex1 = exit_decision_ns_v2(t1, 1)   # 09:40:00
    t_ex2 = exit_decision_ns_v2(t2, 1)
    t_ex3 = exit_decision_ns_v2(t3, 1)
    d0_off = _offset("2024-07-01")

    # 截点 t1:
    # - 000001: BUY, beta=1.80, V_hat=100k -> beta*V = 180k
    # - 000002: SELL, beta=0.90, V_hat=100k -> beta*V = 90k
    # - 000003: SELL, beta=0.90, V_hat=100k -> beta*V = 90k (1高Beta买 配 2低Beta卖 -> 精确 180k == 180k!)
    # - 000004: BUY, 低流动性 0.10*100k=10k < 20k -> 必须被 U4 预裁剪!
    # 截点 t2:
    # - 000001: BUY (在途锁重叠!) + 000002: SELL (在途锁重叠!) -> 必须被 U4 预过滤!
    # 截点 t3:
    # - 000005: 仅 SELL 无 BUY -> 单边裸空必须被拦截!
    rows_d = np.array([0, 0, 0, 0, 0, 0, 0], dtype=np.int16)
    rows_c = np.array([0, 1, 2, 3, 0, 1, 4], dtype=np.int32)
    rows_b = np.full(7, 2, dtype=np.uint8)
    rows_dec = np.array([t1, t1, t1, t1, t2, t2, t3], dtype=np.int64)
    rows_ex = np.array([t_ex1, t_ex1, t_ex1, t_ex1, t_ex2, t_ex2, t_ex3], dtype=np.int64)
    pre_b = np.full(7, 10.00)
    pre_a = np.full(7, 10.00)  # 整数 10 元确保 10000 股精确 = 100,000 RMB
    liq = np.array([5e6, 5e6, 5e6, 1e5, 5e6, 5e6, 5e6])  # idx 3: 10% = 10k < 20k!
    beta = np.array([1.80, 0.90, 0.90, 1.00, 1.80, 0.90, 1.20])
    eb = np.array([45.0, -5.0, -5.0, 80.0, 40.0, -5.0, -5.0])
    es = np.array([-5.0, 42.0, 40.0, -5.0, -5.0, 40.0, 60.0])
    rel = d0_off + rows_ex

    sel_rows, sel_is_buy, sel_scores, audit = select_u4_beta_paired_events(
        cand_indices=np.arange(7, dtype=np.int64),
        day_idx=rows_d, days=days, code_id=rows_c, all_codes=codes,
        market_board=rows_b, decision_at_ns=rows_dec, exit_decision_at_ns=rows_ex,
        pre_bid1=pre_b, pre_ask1=pre_a, prior_liq_rmb=liq, beta_20d=beta,
        edge_buy_bp=eb, edge_sell_bp=es,
        allow_buy=np.ones(7, dtype=bool), allow_sell=np.ones(7, dtype=bool),
        release_abs_buy_ns=rel, release_abs_sell_ns=rel,
    )
    assert sel_rows.tolist() == [0, 1, 2]
    assert sel_is_buy.tolist() == [True, False, False]
    assert audit["pre_filtered_below_20k_count"] == 1
    assert audit["pre_filtered_overlap_count"] == 2
    assert audit["unbalanced_or_one_sided_cutoffs_skipped"] == 2
    assert audit["overall_rel_beta_imbalance"] < 1e-12

    # 将获放行的 U4 配对事件送入冻结 Stage3：构造普涨 +200 bp * beta 市场冲击 + 纯净 Alpha (+50 bp 买 / -50 bp 卖)
    book = BookDepthTable.from_mapping({"00": {"09:35": 0.0}})
    mkt_shock_bp = 200.0
    evs_paired: list[SignalEvent] = []
    evs_naked_sell: list[SignalEvent] = []
    for r_i, is_b, sc in zip(sel_rows.tolist(), sel_is_buy.tolist(), sel_scores.tolist()):
        alpha_bp = 50.0 if is_b else -50.0
        px_out = 10.0 * (1.0 + (mkt_shock_bp * beta[r_i] + alpha_bp) * 1e-4)
        ev = SignalEvent(
            date="2024-07-01", code=codes[rows_c[r_i]], side=("buy" if is_b else "sell"), score=sc,
            max_feature_available_at_ns=int(rows_dec[r_i] - SECOND_NS), decision_at_ns=int(rows_dec[r_i]),
            exec_window_start_ns=int(rows_dec[r_i] + 1), exec_window_end_ns=int(rows_dec[r_i] + 60 * SECOND_NS),
            exit_decision_at_ns=int(rows_ex[r_i]),
            pre_bid1=10.0, pre_ask1=10.0, prior_20d_3m_turnover_median_rmb=5_000_000.0,
            pre_halted=False, board="00",
            exit_bid1=px_out, exit_ask1=px_out, exit_halted=False,
            next_snap_avail_ns=int(rows_dec[r_i] + 3 * SECOND_NS),
            next_snap_bid1=10.0, next_snap_ask1=10.0, next_snap_locked=False,
            entry_book_sweep_extra_bp=0.0, exit_book_sweep_extra_bp=0.0,
        )
        evs_paired.append(ev)
        if not is_b:
            evs_naked_sell.append(ev)

    rep_paired = evaluate_dual_anchor(evs_paired, oof_dates=("2024-07-01", "2024-07-02"), book_depth=book, position_mode="stage3_100k_compromise")
    rep_naked = evaluate_dual_anchor(evs_naked_sell, oof_dates=("2024-07-01", "2024-07-02"), book_depth=book, position_mode="stage3_100k_compromise")
    assert rep_paired.causal_next_snap_taker is not None and rep_naked.causal_next_snap_taker is not None
    assert rep_paired.causal_next_snap_taker.filled_trades == 3
    assert rep_paired.causal_next_snap_taker.skipped_below_20k_count == 0
    assert rep_paired.causal_next_snap_taker.blocked_overlap_count == 0
    # 裸空卖单在 +200 bp 普涨日巨亏，而 U4 20d-Beta 配对组合彻底消除普涨 Beta 暴露并稳赚纯净 Alpha!
    assert rep_naked.causal_next_snap_taker.total_pnl_rmb is not None and rep_naked.causal_next_snap_taker.total_pnl_rmb < -2000.0
    assert rep_paired.causal_next_snap_taker.total_pnl_rmb is not None and rep_paired.causal_next_snap_taker.total_pnl_rmb > 1200.0


# =============================================================================
# 10. 永久停牌股混入下准入缓存零击穿 + 物理切片根除未准入列深度 1 孤立树（瑕疵 B）
# =============================================================================

def test_10_perm_suspended_zero_cache_thrash_and_flaw_b_zero_disallowed_splits() -> None:
    rng = np.random.default_rng(2026)
    n_days, n_slots, n_stocks = 36, 3, 28
    days = [f"2024-{(6 + d // 15):02d}-{(d % 15) + 1:02d}" for d in range(n_days)]
    day_idx = np.repeat(np.arange(n_days, dtype=np.int16), n_slots * n_stocks)
    slot_id = np.tile(np.repeat(np.arange(n_slots, dtype=np.uint8), n_stocks), n_days)
    n = len(day_idx)
    is_grid = np.ones(n, dtype=bool)
    base_X = np.asfortranarray(rng.normal(0.0, 1.0, size=(n, 5)).astype(np.float32))
    y_res = rng.normal(0.0, 40.0, size=n)

    # 每天每截面混入 1 只永久停牌/退市股 (mat_day == n_days)
    mat_day = day_idx.astype(np.int32).copy()
    mat_day[::n_stocks] = n_days

    cand_X = np.asfortranarray(rng.normal(0.0, 1.0, size=(n, 3)).astype(np.float32))
    cand_X[:, 0] = (0.05 * y_res + rng.normal(0.0, 0.4, size=n)).astype(np.float32)  # 真准入列
    # cand_X[:, 2] 设为在未成熟行与测试集具有超强信号，但在训练成熟集纯噪声（必不准入！）
    cand_X[day_idx >= 25, 2] = (y_res[day_idx >= 25] * 100.0).astype(np.float32)

    day_all_rows, day_slot_rows = _build_grid_valid_day_sections(
        day_idx=day_idx, slot_id=slot_id, base_grid_valid=is_grid, n_days=n_days, n_slots=n_slots,
    )
    fold_fds = (18, 25, 32)
    adm_idx = PrecomputedFoldAdmissionIndex(
        day_all_rows=day_all_rows, day_slot_rows=day_slot_rows, mat_day_both=mat_day,
        base_X=base_X, cand_X=cand_X, cand_names=("admitted_sig", "noise_col", "adversarial_unadmitted"),
        y_resid=y_res, train_days_str=days, fold_first_day_indices=fold_fds, n_workers=4,
    )
    assert adm_idx.open_rows_filtered == max(fold_fds) * n_slots
    assert adm_idx.dynamic_sections_computed == 0
    assert adm_idx.static_sections_computed == n_slots * max(fold_fds)

    admitted_cols, _ = adm_idx.admit_fold(25)
    assert "admitted_sig" in admitted_cols
    assert "adversarial_unadmitted" not in admitted_cols
    assert adm_idx.admit_cache_hit_folds == 1 and adm_idx.admit_fallback_folds == 0

    # 校验 admit_fold_prefix 与独立前 2 列建索引的 BH-FDR 统计量逐位等价 (atol <= 1e-12)
    adm_pref_cols, det_pref = admit_fold_prefix(adm_idx, 25, 2)
    adm_sub_standalone = PrecomputedFoldAdmissionIndex(
        day_all_rows=day_all_rows, day_slot_rows=day_slot_rows, mat_day_both=mat_day,
        base_X=base_X, cand_X=cand_X[:, :2], cand_names=("admitted_sig", "noise_col"),
        y_resid=y_res, train_days_str=days, fold_first_day_indices=fold_fds, n_workers=2,
    )
    adm_ref_cols, det_ref = adm_sub_standalone.admit_fold(25)
    assert adm_pref_cols == adm_ref_cols
    for cn in ("admitted_sig", "noise_col"):
        for kf in ("coverage", "orth_ic_mean", "orth_ic_t", "p_value", "fdr_q_value"):
            assert abs(float(det_pref["candidates"][cn][kf]) - float(det_ref["candidates"][cn][kf])) < 1e-12

    # 瑕疵 B 对抗验证：向非准入列注入与标签 100% 线性重合的巨幅特征，断言物理切片后模型预测逐位 0 变化！
    tr_idx = np.flatnonzero((day_idx < 25) & (mat_day < 25))
    te_idx = np.flatnonzero(day_idx >= 25)
    haz_extra = np.asfortranarray(rng.normal(0.0, 1.0, size=(n, 2)).astype(np.float32))
    y_std = y_res / 40.0
    cand_a = cand_X.copy(order="F")
    cand_b = cand_X.copy(order="F")
    cand_a[:, 2] = (y_std * 50.0).astype(np.float32)
    cand_b[:, 2] = (-y_std * 50.0 + 777.0).astype(np.float32)

    p_a, pb_a, ps_a, _, _, fa_a = fit_predict_wave2_fold_models(
        base_X=base_X, cand_X=cand_a, haz_extra_X=haz_extra, haz_base_idx=(0, 1), adm_idx=[0],
        tr_idx=tr_idx, te_idx=te_idx, y_std=y_std,
        buy_f5_def=(y_std < -1.5), sell_f5_def=(y_std > 1.5),
        buy_gross_bp=y_res, sell_gross_bp=-y_res, n_workers=2,
    )
    p_b, pb_b, ps_b, _, _, fa_b = fit_predict_wave2_fold_models(
        base_X=base_X, cand_X=cand_b, haz_extra_X=haz_extra, haz_base_idx=(0, 1), adm_idx=[0],
        tr_idx=tr_idx, te_idx=te_idx, y_std=y_std,
        buy_f5_def=(y_std < -1.5), sell_f5_def=(y_std > 1.5),
        buy_gross_bp=y_res, sell_gross_bp=-y_res, n_workers=2,
    )
    assert fa_a["tree_input_n_features_in"] == 5 + 1
    assert fa_a["disallowed_feature_splits"] == 0
    assert np.array_equal(p_a, p_b)
    assert np.array_equal(pb_a, pb_b)
    assert np.array_equal(ps_a, ps_b)


# =============================================================================
# 11. Arm W0 vs Arm W1 对称门控硬断言与深市 TrialLedger 6 -> 7（对齐 spec.inherited_trial_count=6）
# =============================================================================

def test_11_symmetric_gating_and_trial_ledger_6_to_7(tmp_path: Path) -> None:
    assert_symmetric_arm_gating(WAVE2_SYMMETRIC_GATING, dict(WAVE2_SYMMETRIC_GATING), varied_dimension="features")
    bad_gating = dict(WAVE2_SYMMETRIC_GATING, pava_uncertainty_gate="point_estimate_only")
    with pytest.raises(AsymmetricBaselineError):
        assert_symmetric_arm_gating(WAVE2_SYMMETRIC_GATING, bad_gating, varied_dimension="features")

    tl = TrialLedger(tmp_path / "trial_ledger_xshe_wave2.json", market="XSHE", initial_inherited_trials=6)
    assert tl.trial_count == 6
    with pytest.raises(DilutionParadoxError):
        tl.record_wave(
            wave_id="w2_bad", hypothesis_family="fam_w2",
            neutral_hac={"n_days": 308, "mean_delta_bp": 1.0, "se_bp": 0.3, "t_stat": 3.3, "ci95_low_bp": 0.41},
            scope_expanded=True, metric_aggregation="per_trade_mean",
        )
    entry = tl.record_wave(
        wave_id="wave2_dual_base_synthesis_rclock_orth_lcb_neutral_v1",
        hypothesis_family="dual_base_rclock_l2_orth23_fullcost_lcb_beta_paired_v1",
        neutral_hac={"n_days": 308, "mean_delta_bp": 2.4, "se_bp": 0.6, "t_stat": 4.0, "ci95_low_bp": 1.22},
        scope_expanded=True, metric_aggregation="daily_total",
    )
    assert tl.trial_count == 7
    assert entry["trial_number"] == 7
    assert_zero_security_codes(tl.to_dict())


# =============================================================================
# 12. 端到端本地合成 eval-wave2（Arm W0 vs W1 + 五阶正交消融 + U2 切片 + 逐日分侧序列 + 默认台账 6->7 及显式覆盖）
# =============================================================================

def test_12_end_to_end_synthetic_eval_wave2_full_pipeline(tmp_path: Path) -> None:
    # 构造 2 个预热月 (2024-05: 10d, 2024-06: 10d) + 2 个 OOF 月 (2024-07: 10d, 2024-08: 10d)
    days = [
        *[f"2024-05-{d:02d}" for d in range(6, 16)],
        *[f"2024-06-{d:02d}" for d in range(3, 13)],
        *[f"2024-07-{d:02d}" for d in range(1, 11)],
        *[f"2024-08-{d:02d}" for d in range(1, 11)],
    ]
    panel_root, bridge_root = _build_synthetic_local_world(tmp_path, days=days, n_stocks=24, seed=20261223)

    spec_p = tmp_path / "spec.json"
    spec_p.write_text(json.dumps(_make_sample_spec_doc()), encoding="utf-8")
    bridge_c_p = tmp_path / "bridge_contract.json"
    bridge_c_p.write_text(json.dumps(_make_sample_bridge_contract_doc()), encoding="utf-8")
    book_p = REAL_BOOK_JSON_PATH if REAL_BOOK_JSON_PATH.is_file() else None
    if book_p is None:
        pytest.skip("需要本地冻结 book.json 以核验 EXPECTED_BOOK_SHA256")

    out_dir = tmp_path / "eval_out"
    # 默认 initial_inherited_trials=None 必须自动读取 spec.inherited_trial_count (=6 -> 7)
    report = run_wave2_eval(
        spec_path=spec_p,
        bridge_contract_path=bridge_c_p,
        book_json_path=book_p,
        bridge_root=bridge_root,
        panel_root=panel_root,
        out_dir=out_dir,
        max_horizon_workers=1,
        n_fold_workers=2,
        horizons_subset=("3m", "5m"),
        benchmark_only=False,
    )

    assert report["database_queries"] == 0
    assert report["oof_days"] == 20
    assert report["trial_count_before"] == 6
    assert report["trial_count_after"] == 7
    assert report["causal_invariance_summary"]["all_passed"] is True
    assert report["causal_invariance_summary"]["all_poison_1tick_negative_controls_caught"] is True

    # 验证显式传入 initial_inherited_trials 仍精确按显式值执行（同时校验 CLI 解析默认 None）
    parsed_default = wave2_cli.build_parser().parse_args([
        "eval-wave2",
        "--spec-path", str(spec_p),
        "--bridge-contract", str(bridge_c_p),
        "--book-json", str(book_p),
        "--bridge-root", str(bridge_root),
        "--work-dir", str(out_dir),
    ])
    assert parsed_default.initial_inherited_trials is None
    assert parsed_default.max_horizon_workers == 1
    assert parsed_default.n_fold_workers == 8

    out_override = tmp_path / "eval_out_override"
    rep_ov = run_wave2_eval(
        spec_path=spec_p,
        bridge_contract_path=bridge_c_p,
        book_json_path=book_p,
        bridge_root=bridge_root,
        panel_root=panel_root,
        out_dir=out_override,
        max_horizon_workers=1,
        n_fold_workers=2,
        horizons_subset=("5m",),
        benchmark_only=False,
        initial_inherited_trials=9,
    )
    assert rep_ov["trial_count_before"] == 9
    assert rep_ov["trial_count_after"] == 10

    h5 = report["horizons"]["5m"]
    assert "stage3_100k_compromise" in h5["modes"]
    assert "stage2_unit" in h5["modes"]
    for arm_k in ("arm_w0", "arm_w1"):
        btk = h5["modes"]["stage3_100k_compromise"][arm_k]["by_trigger_kind"]
        assert "grid18_only" in btk and "u2_confirmed_wakeup_only" in btk
        assert "filled_trades" in btk["grid18_only"] and "account_daily_mean_bp" in btk["grid18_only"]
        assert "filled_trades" in btk["u2_confirmed_wakeup_only"] and "account_daily_mean_bp" in btk["u2_confirmed_wakeup_only"]
    assert "grid18_only" in h5["u2_trigger_slices_stage3"]["arm_w1"]
    assert "grid18_plus_l10_confirmed_wakeup" in h5["u2_trigger_slices_stage3"]["arm_w1"]

    ladder = h5["orthogonal_ablation_ladder_stage3"]
    assert ladder["order"] == [
        "B1_raw",
        "plus_U2_l10_wake",
        "plus_U3_fullcost_pava_lcb",
        "plus_U4_beta_paired",
        "plus_U5_dual_base",
    ]
    assert "B1_raw__to__plus_U5_dual_base" in ladder["step_deltas_account_daily_pnl_bp"]

    # 校验 20 日（全期 308 维）逐日整户与分侧净收益序列及加和守恒
    ds_w1 = h5["daily_series_stage3_causal_next_snap_taker"]["arm_w1"]
    assert ds_w1["n_days"] == 20
    assert len(ds_w1["account_daily_pnl_bp"]) == 20
    assert len(ds_w1["buy_account_daily_pnl_bp"]) == 20
    assert len(ds_w1["sell_account_daily_pnl_bp"]) == 20
    assert ds_w1["side_sum_conservation_max_err_bp"] < 1e-9

    # 核验全部落盘 JSON 零证券代码与非准入列零分裂
    for jf in out_dir.glob("*.json"):
        assert_zero_security_codes(json.loads(jf.read_text(encoding="utf-8")))
    adm_audit = json.loads((out_dir / "wave2_fold_feature_admission_audit.json").read_text(encoding="utf-8"))
    for f_rec in adm_audit["by_horizon"]["5m"]:
        assert f_rec["arm_w0_tree_audit"]["disallowed_feature_splits"] == 0
        assert f_rec["arm_w1_tree_audit"]["disallowed_feature_splits"] == 0


# =============================================================================
# 13. CLI 子命令 validate-contracts 与 benchmark-warmup-0oof（<=2024-06-28, 0 OOF 日, 0 试验消耗）
# =============================================================================

def test_13_cli_validate_contracts_and_warmup_0oof_benchmark(tmp_path: Path) -> None:
    if not REAL_BOOK_JSON_PATH.is_file():
        pytest.skip("需要本地冻结 book.json 以核验 EXPECTED_BOOK_SHA256")
    # 构造含预热期 (<=2024-06-28) 与 OOF 日 (2024-07-01..07-03) 的完整开发期整表，
    # 验证 benchmark-warmup-0oof 可在完整封存 daily_priors.parquet 上运行且严格做到 0 OOF 日接触
    warmup_days = [
        *[f"2024-03-{d:02d}" for d in range(4, 14)],
        *[f"2024-04-{d:02d}" for d in range(8, 18)],
        *[f"2024-05-{d:02d}" for d in range(6, 16)],
        *[f"2024-06-{d:02d}" for d in range(17, 27)],
    ]
    all_dev_days = [*warmup_days, "2024-07-01", "2024-07-02", "2024-07-03"]
    panel_root, bridge_root = _build_synthetic_local_world(tmp_path, days=all_dev_days, n_stocks=18, seed=77)
    spec_p = tmp_path / "spec.json"
    spec_p.write_text(json.dumps(_make_sample_spec_doc()), encoding="utf-8")
    bridge_c_p = tmp_path / "bridge_contract.json"
    bridge_c_p.write_text(json.dumps(_make_sample_bridge_contract_doc()), encoding="utf-8")

    val_dir = tmp_path / "val_out"
    rc_val = wave2_cli.main([
        "validate-contracts",
        "--spec-path", str(spec_p),
        "--bridge-contract", str(bridge_c_p),
        "--book-json", str(REAL_BOOK_JSON_PATH),
        "--bridge-root", str(bridge_root),
        "--work-dir", str(val_dir),
    ])
    assert rc_val == 0
    val_doc = json.loads((val_dir / "contracts_validation_receipt.json").read_text(encoding="utf-8"))
    assert val_doc["status"] == "ok"
    assert val_doc["bridge_probe"]["daily_priors_unique_days"] == len(all_dev_days)
    assert_zero_security_codes(val_doc)

    warm_dir = tmp_path / "warm_out"
    rc_warm = wave2_cli.main([
        "benchmark-warmup-0oof",
        "--spec-path", str(spec_p),
        "--bridge-contract", str(bridge_c_p),
        "--book-json", str(REAL_BOOK_JSON_PATH),
        "--bridge-root", str(bridge_root),
        "--panel-root", str(panel_root),
        "--work-dir", str(warm_dir),
        "--horizons", "5m",
        "--max-horizon-workers", "1",
    ])
    assert rc_warm == 0
    warm_doc = json.loads((warm_dir / "warmup_0oof_benchmark_receipt.json").read_text(encoding="utf-8"))
    assert warm_doc["oof_days_touched"] == 0
    assert warm_doc["trial_budget_consumed"] == 0
    assert warm_doc["last_day"] <= "2024-06-28"
    assert warm_doc["projected_425d_6h_wall_s"] > 0.0
    assert_zero_security_codes(warm_doc)

    # 校验 SHA256SUMS.txt 逐字节闭环
    sums_lines = (warm_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").strip().splitlines()
    assert len(sums_lines) >= 1
    for line in sums_lines:
        digest, fname = line.split("  ", 1)
        assert sha256((warm_dir / fname).read_bytes()).hexdigest() == digest


# =============================================================================
# 14. 零证券代码门禁对 6 位疑似代码与回执载荷的双向断言
# =============================================================================

def test_14_zero_security_codes_strict_guard(tmp_path: Path) -> None:
    good_p = tmp_path / "good_bridge.json"
    good_p.write_text(json.dumps(_make_sample_bridge_contract_doc()), encoding="utf-8")
    summary = validate_bridge_contract(good_p)
    assert_zero_security_codes(summary)

    # 验证含 6 位数字证券代码或 093500 疑似代码字面量必被拦截
    with pytest.raises(ValueError):
        assert_zero_security_codes({"bad_field": "stock 000001 leaked"})
    with pytest.raises(ValueError):
        assert_zero_security_codes({"bad_key_093500": 1})


# =============================================================================
# 15. U4 状态机对 t0+3s 入场锁死未成交单的因果事后回滚（零 3s 前视 + 与冻结 eval_kernel 100% 成交对齐）
# =============================================================================

def test_15_u4_causal_entry_lock_rollback_zero_3s_lookahead_and_eval_kernel_parity() -> None:
    days = ["2024-07-01", "2024-07-02"]
    codes = ["000001", "000002", "000003"]
    d0_off = _offset("2024-07-01")
    t1 = DECISION_CUTOFFS_NS_V2[1]                 # 09:35:00
    t1_ack = t1 + 3 * SECOND_NS                    # 09:35:03 (未成交回报时刻)
    t_inflight = t1 + 2 * SECOND_NS                # 09:35:02 (在途窗口 [t1, t1_ack] 内，必须仍保持锁定!)
    t2 = DECISION_CUTOFFS_NS_V2[2]                 # 09:40:00 (ack < t2，已因果回滚!)
    t_ex1 = exit_decision_ns_v2(t1, 2)             # 15m -> 09:50:00 (覆盖 09:40:00，若不回滚必撞 active_locks!)
    t_ex_in = exit_decision_ns_v2(t_inflight, 2)
    t_ex2 = exit_decision_ns_v2(t2, 2)

    # 行构造（全部默认 buy_quota_rmb = 100,000，若 09:35:00 未回滚则 09:40:00 同时被 active_locks 与 buy_quota=0 双杀）：
    # - 截点 t1 (09:35:00): row 0 = 000001 BUY (在 09:35:03 锁死未成交!), row 1 = 000002 SELL (成交)
    # - 截点 t_inflight (09:35:02): row 2 = 000001 BUY (在 3s 窗口内，应被在途锁拦截!), row 3 = 000003 SELL
    # - 截点 t2 (09:40:00): row 4 = 000001 BUY (ack 09:35:03 < 09:40:00 -> 因果回滚恢复额度与在途锁，重新入选!),
    #                       row 5 = 000003 SELL (成交)
    rows_d = np.zeros(6, dtype=np.int16)
    rows_c = np.array([0, 1, 0, 2, 0, 2], dtype=np.int32)
    rows_b = np.full(6, 2, dtype=np.uint8)
    rows_dec = np.array([t1, t1, t_inflight, t_inflight, t2, t2], dtype=np.int64)
    rows_ex = np.array([t_ex1, t_ex1, t_ex_in, t_ex_in, t_ex2, t_ex2], dtype=np.int64)
    pre_b = np.full(6, 10.00)
    pre_a = np.full(6, 10.00)
    liq = np.full(6, 5_000_000.0)
    beta = np.ones(6, dtype=np.float64)
    eb = np.array([40.0, -5.0, 50.0, -5.0, 45.0, -5.0])
    es = np.array([-5.0, 40.0, -5.0, 50.0, -5.0, 45.0])
    rel = d0_off + rows_ex
    ack = d0_off + np.array([t1_ack, t1_ack, t_inflight + 3 * SECOND_NS, t_inflight + 3 * SECOND_NS, t2 + 3 * SECOND_NS, t2 + 3 * SECOND_NS], dtype=np.int64)

    fail_b_locked = np.array([True, False, False, False, False, False], dtype=bool)
    fail_b_ok = np.zeros(6, dtype=bool)
    fail_s_ok = np.zeros(6, dtype=bool)

    sel_locked, is_b_locked, sc_locked, aud_locked = select_u4_beta_paired_events(
        cand_indices=np.arange(6, dtype=np.int64),
        day_idx=rows_d, days=days, code_id=rows_c, all_codes=codes,
        market_board=rows_b, decision_at_ns=rows_dec, exit_decision_at_ns=rows_ex,
        pre_bid1=pre_b, pre_ask1=pre_a, prior_liq_rmb=liq, beta_20d=beta,
        edge_buy_bp=eb, edge_sell_bp=es,
        allow_buy=np.ones(6, dtype=bool), allow_sell=np.ones(6, dtype=bool),
        release_abs_buy_ns=rel, release_abs_sell_ns=rel,
        entry_ack_abs_ns=ack, entry_failed_buy=fail_b_locked, entry_failed_sell=fail_s_ok,
    )
    sel_ok, is_b_ok, _, aud_ok = select_u4_beta_paired_events(
        cand_indices=np.arange(6, dtype=np.int64),
        day_idx=rows_d, days=days, code_id=rows_c, all_codes=codes,
        market_board=rows_b, decision_at_ns=rows_dec, exit_decision_at_ns=rows_ex,
        pre_bid1=pre_b, pre_ask1=pre_a, prior_liq_rmb=liq, beta_20d=beta,
        edge_buy_bp=eb, edge_sell_bp=es,
        allow_buy=np.ones(6, dtype=bool), allow_sell=np.ones(6, dtype=bool),
        release_abs_buy_ns=rel, release_abs_sell_ns=rel,
        entry_ack_abs_ns=ack, entry_failed_buy=fail_b_ok, entry_failed_sell=fail_s_ok,
    )

    # (a) 零 3 秒前视：t1 (09:35:00) 与在途窗口 t_inflight (09:35:02) 的配对结果对 09:35:03 锁死状态完全不变!
    assert sel_locked[:2].tolist() == [0, 1]
    assert sel_ok[:2].tolist() == [0, 1]
    assert is_b_locked[:2].tolist() == is_b_ok[:2].tolist() == [True, False]
    assert 2 not in sel_locked.tolist()  # 09:35:02 仍处于 [09:35:00, 09:35:03] 在途锁内!
    assert aud_locked["pre_filtered_overlap_count"] == 1

    # (b) 因果事后回滚：若 09:35:03 成交，09:40:00 被锁且额度耗尽（仅放行 0, 1）；
    #     若 09:35:03 锁死未成交，09:40:00 触发回滚恢复额度与在途锁，重新放行 [4, 5]!
    assert sel_ok.tolist() == [0, 1]
    assert aud_ok["causal_entry_lock_rollbacks"] == 0
    assert sel_locked.tolist() == [0, 1, 4, 5]
    assert is_b_locked.tolist() == [True, False, True, False]
    assert aud_locked["causal_entry_lock_rollbacks"] == 1

    # (c) 与冻结 eval_kernel.causal_next_snap_taker 成交笔数、锁死计数、重叠与额度跳过 100% 对齐
    book = BookDepthTable.from_mapping({"00": {"09:35": 0.0, "09:40": 0.0}})
    evs: list[SignalEvent] = []
    for r_i, is_b, sc in zip(sel_locked.tolist(), is_b_locked.tolist(), sc_locked.tolist()):
        is_failed = bool(fail_b_locked[r_i]) if is_b else False
        evs.append(SignalEvent(
            date="2024-07-01", code=codes[rows_c[r_i]], side=("buy" if is_b else "sell"), score=sc,
            max_feature_available_at_ns=int(rows_dec[r_i] - SECOND_NS), decision_at_ns=int(rows_dec[r_i]),
            exec_window_start_ns=int(rows_dec[r_i] + 1), exec_window_end_ns=int(rows_dec[r_i] + 60 * SECOND_NS),
            exit_decision_at_ns=int(rows_ex[r_i]),
            pre_bid1=10.0, pre_ask1=10.0, prior_20d_3m_turnover_median_rmb=5_000_000.0,
            pre_halted=False, board="00",
            exit_bid1=10.05 if is_b else 9.95, exit_ask1=10.05 if is_b else 9.95, exit_halted=False,
            next_snap_avail_ns=int(rows_dec[r_i] + 3 * SECOND_NS),
            next_snap_bid1=0.0 if is_failed else 10.0,
            next_snap_ask1=0.0 if is_failed else 10.0,
            next_snap_locked=is_failed,
            entry_book_sweep_extra_bp=0.0, exit_book_sweep_extra_bp=0.0,
        ))
    rep = evaluate_dual_anchor(evs, oof_dates=("2024-07-01", "2024-07-02"), book_depth=book, position_mode="stage3_100k_compromise")
    assert rep.causal_next_snap_taker is not None
    assert rep.causal_next_snap_taker.blocked_entry_lock_count == 1
    assert rep.causal_next_snap_taker.blocked_overlap_count == 0
    assert rep.causal_next_snap_taker.skipped_below_20k_count == 0
    assert rep.causal_next_snap_taker.filled_trades == 3  # row 1 (sell), row 4 (buy), row 5 (sell) 全部实收成交!


# =============================================================================
# 16. 高速零拷贝 med/sd、双臂单遍联合正规方程与月折级并发的数学等价性与线程无关确定性
# =============================================================================

def test_16_fast_med_sd_and_fold_parallel_exact_equivalence_and_determinism(tmp_path: Path) -> None:
    rng = np.random.default_rng(20261223)
    n, p_base, p_cand = 12_000, 8, 10
    base_X = np.asfortranarray(rng.normal(1.5, 2.3, size=(n, p_base)).astype(np.float32))
    cand_X = np.asfortranarray(rng.normal(-0.8, 1.7, size=(n, p_cand)).astype(np.float32))
    # 注入各种边界：部分 NaN（奇/偶有限样本）、全 NaN 列、常量列、极大偏置均值
    base_X[::7, 1] = np.nan
    base_X[:11, 2] = np.nan
    base_X[:, 3] = np.nan
    base_X[:, 4] = 42.0
    base_X[:, 5] = (1e4 + rng.normal(0.0, 0.5, size=n)).astype(np.float32)
    cand_X[::5, 2] = np.nan

    prefix_end = 9_500
    prefix_mask = np.ones(prefix_end, dtype=bool)
    prefix_mask[8_800:9_000:3] = False  # 模拟跨折未成熟 F5 掩码行
    tr_idx = np.flatnonzero(prefix_mask)
    te_idx = np.arange(prefix_end, n, dtype=np.int64)

    # (a) compute_col_med_sd_fast (tr_idx 模式与 prefix+mask 模式) 与原 _compute_col_med_sd_lowmem 逐位等价
    med_ref, sd_ref = _compute_col_med_sd_lowmem(base_X, tr_idx, n_workers=2)
    med_tr, sd_tr = compute_col_med_sd_fast(base_X, tr_idx=tr_idx, n_workers=2)
    med_pf, sd_pf = compute_col_med_sd_fast(base_X, prefix_end=prefix_end, prefix_mask=prefix_mask, n_workers=2)
    assert np.allclose(med_tr, med_ref, atol=1e-12, rtol=0.0)
    assert np.allclose(sd_tr, sd_ref, atol=1e-11, rtol=1e-11)
    assert np.allclose(med_pf, med_ref, atol=1e-12, rtol=0.0)
    assert np.allclose(sd_pf, sd_ref, atol=1e-11, rtol=1e-11)

    # 纯无掩码连续前缀也精确等价
    tr_all = np.arange(prefix_end, dtype=np.int64)
    med_ref_all, sd_ref_all = _compute_col_med_sd_lowmem(base_X, tr_all, n_workers=2)
    med_pf_all, sd_pf_all = compute_col_med_sd_fast(base_X, prefix_end=prefix_end, prefix_mask=None, n_workers=2)
    assert np.allclose(med_pf_all, med_ref_all, atol=1e-12, rtol=0.0)
    assert np.allclose(sd_pf_all, sd_ref_all, atol=1e-11, rtol=1e-11)

    # (b) 双臂单遍联合正规方程 fit_predict_wave2_dual_arm_fold vs 两次独立串行 fit_predict_wave2_fold_models 逐位等价 (atol <= 1e-10)
    haz_w0 = np.asfortranarray(rng.normal(0.0, 1.0, size=(n, 3)).astype(np.float32))
    haz_w1 = np.asfortranarray(np.column_stack([haz_w0, rng.normal(0.0, 1.0, size=n).astype(np.float32)]))
    y_std = (0.3 * np.nan_to_num(base_X[:, 0]) + 0.2 * np.nan_to_num(cand_X[:, 1]) + rng.normal(0.0, 0.8, size=n)).astype(np.float64)
    buy_f5 = y_std < -1.2
    sell_f5 = y_std > 1.2
    buy_g = y_std * 35.0
    sell_g = -y_std * 35.0
    adm_w0 = [0, 2, 4]
    adm_w1 = [0, 2, 6, 8]

    p0_ref, p0b_ref, p0s_ref, lb0_ref, ls0_ref, _ = fit_predict_wave2_fold_models(
        base_X=base_X, cand_X=cand_X[:, :5], haz_extra_X=haz_w0, haz_base_idx=(0, 1, 2),
        adm_idx=adm_w0, tr_idx=tr_idx, te_idx=te_idx, y_std=y_std,
        buy_f5_def=buy_f5, sell_f5_def=sell_f5, buy_gross_bp=buy_g, sell_gross_bp=sell_g, n_workers=1,
    )
    p1_ref, p1b_ref, p1s_ref, lb1_ref, ls1_ref, _ = fit_predict_wave2_fold_models(
        base_X=base_X, cand_X=cand_X, haz_extra_X=haz_w1, haz_base_idx=(0, 1, 2),
        adm_idx=adm_w1, tr_idx=tr_idx, te_idx=te_idx, y_std=y_std,
        buy_f5_def=buy_f5, sell_f5_def=sell_f5, buy_gross_bp=buy_g, sell_gross_bp=sell_g, n_workers=1,
    )
    p0_fast, p1_fast, p0b_f, p0s_f, p1b_f, p1s_f, lb_f, ls_f, fa0, fa1, _ = fit_predict_wave2_dual_arm_fold(
        base_X=base_X, all_cand_X=cand_X, n_track_b_cand=5,
        haz_extra_w0=haz_w0, haz_extra_w1=haz_w1, haz_base_idx=(0, 1, 2),
        adm_idx_w0=adm_w0, adm_idx_w1=adm_w1, te_idx=te_idx, y_std=y_std,
        buy_f5_def=buy_f5, sell_f5_def=sell_f5, buy_gross_bp=buy_g, sell_gross_bp=sell_g,
        prefix_end=prefix_end, prefix_mask=prefix_mask, n_col_workers=1,
    )
    assert np.allclose(p0_fast, p0_ref, atol=1e-10, rtol=1e-10)
    assert np.allclose(p1_fast, p1_ref, atol=1e-10, rtol=1e-10)
    assert np.allclose(p0b_f, p0b_ref, atol=1e-10, rtol=1e-10)
    assert np.allclose(p0s_f, p0s_ref, atol=1e-10, rtol=1e-10)
    assert np.allclose(p1b_f, p1b_ref, atol=1e-10, rtol=1e-10)
    assert np.allclose(p1s_f, p1s_ref, atol=1e-10, rtol=1e-10)
    assert abs(lb_f - lb1_ref) < 1e-12 and abs(ls_f - ls1_ref) < 1e-12
    assert fa0["disallowed_feature_splits"] == 0 and fa1["disallowed_feature_splits"] == 0

    # (c) 月折级并发线程数无关确定性：n_fold_workers=1 vs n_fold_workers=4 全量结果逐位完全一致
    days = [
        *[f"2024-05-{d:02d}" for d in range(6, 16)],
        *[f"2024-06-{d:02d}" for d in range(3, 13)],
        *[f"2024-07-{d:02d}" for d in range(1, 11)],
        *[f"2024-08-{d:02d}" for d in range(1, 11)],
    ]
    panel_root, bridge_root = _build_synthetic_local_world(tmp_path, days=days, n_stocks=18, seed=909)
    from research.t0_wave2.dual_base_synthesis_v1 import _make_local_panel_provider

    d_list, read_triad, dp_idx, ref_dc, ind_list = _make_local_panel_provider(
        panel_root=panel_root, bridge_root=bridge_root, max_date=DEV_MAX_DATE,
    )
    bundle = build_wave2_compact_bundle(
        days=d_list, read_day_triad=read_triad, daily_priors=dp_idx,
        ref_by_dc=ref_dc, ind_list=ind_list, n_io_workers=1,
    )
    book = BookDepthTable.from_mapping({"00": {"09:35": 3.0}, "300": {"09:35": 5.0}})
    out_w1 = run_wave2_synthesis_on_dataset(
        bundle, book_depth=book, horizons_subset=("5m",),
        max_horizon_workers=1, n_fold_workers=1, run_ablation_ladder=True, run_factor_screen=False,
    )
    out_w4 = run_wave2_synthesis_on_dataset(
        bundle, book_depth=book, horizons_subset=("5m",),
        max_horizon_workers=1, n_fold_workers=4, run_ablation_ladder=True, run_factor_screen=False,
    )
    ds1 = out_w1["horizons"]["5m"]["daily_series_stage3_causal_next_snap_taker"]["arm_w1"]
    ds4 = out_w4["horizons"]["5m"]["daily_series_stage3_causal_next_snap_taker"]["arm_w1"]
    assert np.allclose(ds1["account_daily_pnl_bp"], ds4["account_daily_pnl_bp"], atol=1e-12, rtol=0.0)
    assert np.allclose(ds1["buy_account_daily_pnl_bp"], ds4["buy_account_daily_pnl_bp"], atol=1e-12, rtol=0.0)
    assert np.allclose(ds1["sell_account_daily_pnl_bp"], ds4["sell_account_daily_pnl_bp"], atol=1e-12, rtol=0.0)
    assert out_w1["horizons"]["5m"]["modes"]["stage3_100k_compromise"]["arm_w1"] == out_w4["horizons"]["5m"]["modes"]["stage3_100k_compromise"]["arm_w1"]
    assert out_w1["horizons"]["5m"]["modes"]["stage3_100k_compromise"]["arm_w0"] == out_w4["horizons"]["5m"]["modes"]["stage3_100k_compromise"]["arm_w0"]


# =============================================================================
# 17. v3 四项无损性能加固逐位等价与零大数组循环泄漏验证
#     (32k 就地 L3 缓冲+分块测试打分、月桶静态缓存+F5 跨折扣除、稀疏 F5 查表、净边际数学剪枝)
# =============================================================================

def test_17_v3_lossless_32k_inplace_monthly_cache_sparse_f5_and_edge_prune(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research.t0_wave2.dual_base_synthesis_v1 as w2_mod

    rng = np.random.default_rng(20261223)

    # (a) 跨持有期月桶预排序缓存 MonthlyBucketMedSdCache + 跨折 F5 排除精确修正（0-ULP 中位数 & atol<=1e-11 标准差）
    n_rows, p_cols = 45_000, 10
    X_f32 = np.asfortranarray(rng.normal(2.0, 3.5, size=(n_rows, p_cols)).astype(np.float32))
    # 注入边界：NaN、-0.0、全 NaN 列、常量列、极大平移偏置列
    X_f32[::9, 0] = np.nan
    X_f32[::13, 1] = np.float32(-0.0)
    X_f32[:17, 2] = np.nan
    X_f32[:, 3] = np.nan
    X_f32[:, 4] = np.float32(19.5)
    X_f32[:, 5] = (5000.0 + rng.normal(0.0, 0.25, size=n_rows)).astype(np.float32)

    cuts = [10_000, 22_000, 35_000, 45_000]
    slice_buckets = [slice(0 if k == 0 else cuts[k - 1], c) for k, c in enumerate(cuts)]
    idx_buckets = [np.arange(0 if k == 0 else cuts[k - 1], c, dtype=np.int64) for k, c in enumerate(cuts)]
    excl_by_fold = [
        np.array([100, 505, 9_999], dtype=np.int64),
        np.empty(0, dtype=np.int64),
        np.arange(21_800, 22_150, 7, dtype=np.int64),
        np.arange(34_900, 35_300, 5, dtype=np.int64),
    ]

    cache_slice = MonthlyBucketMedSdCache(X_f32, slice_buckets, n_workers=4)
    med_s, sd_s = cache_slice.query_by_excl(excl_by_fold, n_workers=4)
    # 同步验证 1D 列视图列表 + 下标数组月桶零拷贝路径
    med_v, sd_v = precompute_exact_med_sd_by_fold(
        [X_f32[:, j] for j in range(p_cols)], idx_buckets, excl_by_fold, n_workers=2,
    )
    assert np.array_equal(med_s, med_v)
    assert np.allclose(sd_s, sd_v, atol=1e-13, rtol=0.0)

    for k, c_end in enumerate(cuts):
        keep_mask = np.ones(c_end, dtype=bool)
        if len(excl_by_fold[k]) > 0:
            keep_mask[excl_by_fold[k]] = False
        m_ref, s_ref = compute_col_med_sd_fast(X_f32, prefix_end=c_end, prefix_mask=keep_mask, n_workers=2)
        assert np.array_equal(med_s[k], m_ref), f"fold {k} median 应 0-ULP 精确匹配"
        assert np.allclose(sd_s[k], s_ref, atol=1e-11, rtol=1e-11), f"fold {k} std 超出容差"

    # (b) 32,768 行就地 L3 缓冲 + 分块测试打分：跨越多个 32k 块（含尾块），校验与单大块等价且零 np.hstack 调用
    n_tot = 145_000
    n_tr_raw = 75_000
    bX = np.asfortranarray(rng.normal(0.0, 1.0, size=(n_tot, 8)).astype(np.float32))
    cX = np.asfortranarray(rng.normal(0.0, 1.0, size=(n_tot, 10)).astype(np.float32))
    bX[::11, 1] = np.nan
    cX[::15, 2] = np.nan
    hx0 = np.asfortranarray(rng.normal(0.0, 1.0, size=(n_tot, 3)).astype(np.float32))
    hx1 = np.asfortranarray(np.column_stack([hx0, rng.normal(0.0, 1.0, size=n_tot).astype(np.float32)]))
    y_s = (0.35 * np.nan_to_num(bX[:, 0]) + 0.25 * np.nan_to_num(cX[:, 1]) + rng.normal(0.0, 0.85, size=n_tot)).astype(np.float64)
    bf5 = y_s < -1.35
    sf5 = y_s > 1.35
    bg = y_s * 32.0
    sg = -y_s * 32.0
    pmask = np.ones(n_tr_raw, dtype=bool)
    pmask[71_000:72_500:5] = False  # 跨折未成熟 F5 排除行
    tr_idx = np.flatnonzero(pmask)
    te_idx = np.arange(n_tr_raw, n_tot, dtype=np.int64)  # 70,000 行 -> 跨 3 个 32,768 分块!
    adm0 = [0, 2, 4]
    adm1 = [0, 2, 6, 8]

    # 用月桶预计算精确 (med, sd) 直接馈入 32k 双臂拟合器
    excl_1 = [np.flatnonzero(~pmask)]
    mb_p, sb_p = precompute_exact_med_sd_by_fold(bX, [slice(0, n_tr_raw)], excl_1, n_workers=2)
    mc_p, sc_p = precompute_exact_med_sd_by_fold(cX, [slice(0, n_tr_raw)], excl_1, n_workers=2)
    mh0_p, sh0_p = precompute_exact_med_sd_by_fold(hx0, [slice(0, n_tr_raw)], excl_1, n_workers=2)
    mh1_p, sh1_p = precompute_exact_med_sd_by_fold(hx1, [slice(0, n_tr_raw)], excl_1, n_workers=2)
    pre_ms_tuple = (mb_p[0], sb_p[0], mc_p[0], sc_p[0], mh0_p[0], sh0_p[0], mh1_p[0], sh1_p[0])

    # 以大块 (250k) 两次独立单臂调用作为参考基准
    p0_ref, p0b_ref, p0s_ref, lb_ref, ls_ref, _ = fit_predict_wave2_fold_models(
        base_X=bX, cand_X=cX[:, :5], haz_extra_X=hx0, haz_base_idx=(0, 1, 2),
        adm_idx=adm0, tr_idx=tr_idx, te_idx=te_idx, y_std=y_s,
        buy_f5_def=bf5, sell_f5_def=sf5, buy_gross_bp=bg, sell_gross_bp=sg,
        chunk_rows=250_000, n_workers=1,
    )
    p1_ref, p1b_ref, p1s_ref, _, _, _ = fit_predict_wave2_fold_models(
        base_X=bX, cand_X=cX, haz_extra_X=hx1, haz_base_idx=(0, 1, 2),
        adm_idx=adm1, tr_idx=tr_idx, te_idx=te_idx, y_std=y_s,
        buy_f5_def=bf5, sell_f5_def=sf5, buy_gross_bp=bg, sell_gross_bp=sg,
        chunk_rows=250_000, n_workers=1,
    )

    # 验证 fit_predict_wave2_dual_arm_fold (32k 就地缓冲 + 跨块测试打分) 全程零 np.hstack 调用且逐位等价
    def _forbid_hstack(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("禁止在 32k 就地双臂拟合器内调用 np.hstack")

    with monkeypatch.context() as mp:
        mp.setattr(np, "hstack", _forbid_hstack)
        p0_32k, p1_32k, p0b_32k, p0s_32k, p1b_32k, p1s_32k, lb_32k, ls_32k, fa0, fa1, _ = fit_predict_wave2_dual_arm_fold(
            base_X=bX, all_cand_X=cX, n_track_b_cand=5,
            haz_extra_w0=hx0, haz_extra_w1=hx1, haz_base_idx=(0, 1, 2),
            adm_idx_w0=adm0, adm_idx_w1=adm1, te_idx=te_idx, y_std=y_s,
            buy_f5_def=bf5, sell_f5_def=sf5, buy_gross_bp=bg, sell_gross_bp=sg,
            prefix_end=n_tr_raw, prefix_mask=pmask, precomputed_med_sd=pre_ms_tuple,
            chunk_rows=32_768, n_col_workers=1,
        )
        # 同时验证更小 chunk_rows=4_096 (18 块训练 + 18 块测试) 结果仍逐位一致且零泄漏
        p0_4k, p1_4k, p0b_4k, p0s_4k, p1b_4k, p1s_4k, lb_4k, ls_4k, _, _, _ = fit_predict_wave2_dual_arm_fold(
            base_X=bX, all_cand_X=cX, n_track_b_cand=5,
            haz_extra_w0=hx0, haz_extra_w1=hx1, haz_base_idx=(0, 1, 2),
            adm_idx_w0=adm0, adm_idx_w1=adm1, te_idx=te_idx, y_std=y_s,
            buy_f5_def=bf5, sell_f5_def=sf5, buy_gross_bp=bg, sell_gross_bp=sg,
            tr_idx=tr_idx, precomputed_med_sd=pre_ms_tuple,
            chunk_rows=4_096, n_col_workers=1,
        )

    assert np.allclose(p0_32k, p0_ref, atol=1e-10, rtol=1e-10)
    assert np.allclose(p1_32k, p1_ref, atol=1e-10, rtol=1e-10)
    assert np.allclose(p0b_32k, p0b_ref, atol=1e-10, rtol=1e-10)
    assert np.allclose(p0s_32k, p0s_ref, atol=1e-10, rtol=1e-10)
    assert np.allclose(p1b_32k, p1b_ref, atol=1e-10, rtol=1e-10)
    assert np.allclose(p1s_32k, p1s_ref, atol=1e-10, rtol=1e-10)
    assert abs(lb_32k - lb_ref) < 1e-12 and abs(ls_32k - ls_ref) < 1e-12
    assert np.allclose(p0_4k, p0_32k, atol=1e-10, rtol=1e-10)
    assert np.allclose(p1_4k, p1_32k, atol=1e-10, rtol=1e-10)
    assert np.allclose(p0b_4k, p0b_32k, atol=1e-10, rtol=1e-10)
    assert np.allclose(p1s_4k, p1s_32k, atol=1e-10, rtol=1e-10)
    assert abs(lb_4k - lb_32k) < 1e-12 and abs(ls_4k - ls_32k) < 1e-12
    assert fa0["disallowed_feature_splits"] == 0 and fa1["disallowed_feature_splits"] == 0

    # (c) 稀疏 F5 顺延查表 lookup_f5_settlement_sparse：跳过 ~95% 即时成交行，对锁死/无量行与全量查表 100% 逐位一致
    f5_days = ("2024-07-01", "2024-07-02", "2024-07-03", "2024-07-04")
    ckpt_t = np.array([*DECISION_CUTOFFS_NS_V2, DECISION_CUTOFFS_NS_V2[-1] + 6 * MINUTE_NS], dtype=np.int64)
    n_c = 12
    ck_b = np.full((len(f5_days), len(ckpt_t), n_c), 10.0, dtype=np.float64)
    ck_a = np.full((len(f5_days), len(ckpt_t), n_c), 10.02, dtype=np.float64)
    ck_h = np.zeros((len(f5_days), n_c), dtype=bool)
    # 第 0 日第 0 只股票全天后续盘口跌停锁死，第 1 日早盘解封至 9.20/9.22
    ck_b[0, 2:, 0] = 0.0
    ck_b[1:, :, 0] = 9.20
    ck_a[1:, :, 0] = 9.22
    cum_adj = np.ones((len(f5_days), n_c), dtype=np.float64)
    term_mk = np.full((len(f5_days), n_c), 10.0, dtype=np.float64)
    f5_tab = build_f5_forward_checkpoint_tables(f5_days, ckpt_t, ck_b, ck_a, ck_h, cum_adj, term_mk)

    n_q = 400
    q_day = (np.arange(n_q) % 3).astype(np.int16)
    q_code = (np.arange(n_q) % n_c).astype(np.int32)
    q_tex = np.full(n_q, DECISION_CUTOFFS_NS_V2[2], dtype=np.int64)
    q_def_px = np.full(n_q, 10.0, dtype=np.float64)
    need_mask = (q_code == 0) & (q_day == 0)  # 仅 ~2.8% 行触发锁死顺延
    assert 0 < int(need_mask.sum()) < n_q // 10

    seen_f5_n: list[int] = []
    orig_lookup = w2_mod.lookup_f5_settlement

    def _counting_lookup(*args: Any, **kwargs: Any) -> Any:
        seen_f5_n.append(len(kwargs["day_idx"]))
        return orig_lookup(*args, **kwargs)

    d_full, c_full, cl_full, ex_full = orig_lookup(
        f5_tab, side_tag="buy", day_idx=q_day, t_exit_ns=q_tex, code_id=q_code,
        ckpt_times_ns=ckpt_t, cum_adj=cum_adj, terminal_mark_unadj=term_mk,
    )
    with monkeypatch.context() as mp:
        mp.setattr(w2_mod, "lookup_f5_settlement", _counting_lookup)
        d_sp, c_sp, cl_sp, ex_sp = lookup_f5_settlement_sparse(
            f5_tab, side_tag="buy", need_mask=need_mask,
            day_idx=q_day, t_exit_ns=q_tex, code_id=q_code, default_px=q_def_px,
            ckpt_times_ns=ckpt_t, cum_adj=cum_adj, terminal_mark_unadj=term_mk,
        )
    assert seen_f5_n == [int(need_mask.sum())]
    assert np.array_equal(d_sp[need_mask], d_full[need_mask])
    assert np.array_equal(c_sp[need_mask], c_full[need_mask])
    assert np.array_equal(cl_sp[need_mask], cl_full[need_mask])
    assert np.array_equal(ex_sp[need_mask], ex_full[need_mask])
    assert np.array_equal(d_sp[~need_mask], q_day[~need_mask].astype(np.int32))
    assert np.array_equal(c_sp[~need_mask], q_tex[~need_mask])

    # (d) 净边际数学必然零损前置剪枝 restore_dual_side_net_edges_pruned：仅在活跃子集调冻结 restore_stock_net_edge_bp 且选中结果 0-ULP 一致
    n_e = 10_000
    cz_e = np.zeros(n_e, dtype=np.float64)
    active_seed = rng.choice(n_e, size=450, replace=False)
    cz_e[active_seed] = rng.choice([-1.0, 1.0], size=450) * rng.uniform(0.05, 1.8, size=450)
    vol_e = rng.uniform(20.0, 90.0, size=n_e)
    sec_e = (np.arange(n_e, dtype=np.int32) // 50)
    al_b_e = rng.random(n_e) > 0.15
    al_s_e = rng.random(n_e) > 0.15
    hs_b_e = rng.uniform(3.0, 15.0, size=n_e)
    hs_s_e = rng.uniform(3.0, 15.0, size=n_e)
    ed_b_e = rng.uniform(2.0, 12.0, size=n_e)
    ed_s_e = rng.uniform(2.0, 12.0, size=n_e)
    pl_b_e = rng.uniform(0.0, 0.08, size=n_e)
    pl_s_e = rng.uniform(0.0, 0.08, size=n_e)
    ll_b_e = rng.uniform(10.0, 60.0, size=n_e)
    ll_s_e = rng.uniform(10.0, 60.0, size=n_e)

    # 全量无剪枝对照
    eb_full = restore_stock_net_edge_bp(
        cz_e, vol_e, sec_e, fee_bp=FEE_BP, half_spread_bp=hs_b_e, extra_depth_bp=ed_b_e,
        lock_prob=pl_b_e, lock_cond_loss_bp=ll_b_e,
    )
    es_full = restore_stock_net_edge_bp(
        -cz_e, vol_e, sec_e, fee_bp=FEE_BP, half_spread_bp=hs_s_e, extra_depth_bp=ed_s_e,
        lock_prob=pl_s_e, lock_cond_loss_bp=ll_s_e,
    )
    eff_b_full = np.where(al_b_e, eb_full, -1e9)
    eff_s_full = np.where(al_s_e, es_full, -1e9)
    best_full = np.maximum(eff_b_full, eff_s_full)
    pick_full = np.flatnonzero(best_full > 0.0)

    seen_restore_n: list[int] = []
    orig_restore = w2_mod.restore_stock_net_edge_bp

    def _counting_restore(*args: Any, **kwargs: Any) -> Any:
        seen_restore_n.append(len(args[0]))
        return orig_restore(*args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(w2_mod, "restore_stock_net_edge_bp", _counting_restore)
        act_idx, eb_act, es_act = restore_dual_side_net_edges_pruned(
            cal_z=cz_e, stock_vol_bp=vol_e, sec_code=sec_e,
            allow_buy=al_b_e, allow_sell=al_s_e, fee_bp=FEE_BP,
            half_spread_buy_bp=hs_b_e, half_spread_sell_bp=hs_s_e,
            extra_depth_buy_bp=ed_b_e, extra_depth_sell_bp=ed_s_e,
            lock_prob_buy=pl_b_e, lock_prob_sell=pl_s_e,
            lock_cond_loss_buy_bp=ll_b_e, lock_cond_loss_sell_bp=ll_s_e,
        )
    assert len(seen_restore_n) == 2
    assert seen_restore_n[0] == seen_restore_n[1] == len(act_idx)
    assert 0 < len(act_idx) < n_e // 10  # 剪掉了 >90% 必不可能为正的候选!
    eff_b_p = np.where(al_b_e[act_idx], eb_act, -1e9)
    eff_s_p = np.where(al_s_e[act_idx], es_act, -1e9)
    best_p = np.maximum(eff_b_p, eff_s_p)
    pick_p_loc = np.flatnonzero(best_p > 0.0)
    assert np.array_equal(act_idx[pick_p_loc], pick_full)
    assert np.array_equal(best_p[pick_p_loc], best_full[pick_full])
    assert np.array_equal(eff_b_p[pick_p_loc] >= eff_s_p[pick_p_loc], eff_b_full[pick_full] >= eff_s_full[pick_full])

    # 全零分数边界（活跃子集为空时不得对空数组调用 restore_stock_net_edge_bp）
    act_empty, eb_empty, es_empty = restore_dual_side_net_edges_pruned(
        cal_z=np.zeros(n_e, dtype=np.float64), stock_vol_bp=vol_e, sec_code=sec_e,
        allow_buy=al_b_e, allow_sell=al_s_e, fee_bp=FEE_BP,
        half_spread_buy_bp=hs_b_e, half_spread_sell_bp=hs_s_e,
        extra_depth_buy_bp=0.0, extra_depth_sell_bp=0.0,
        lock_prob_buy=pl_b_e, lock_prob_sell=pl_s_e,
        lock_cond_loss_buy_bp=ll_b_e, lock_cond_loss_sell_bp=ll_s_e,
    )
    assert len(act_empty) == 0 and len(eb_empty) == 0 and len(es_empty) == 0

    # (e) 端到端流水线核验新增计时与稀疏 F5 诊断字段存在且与线程数无关
    e2e_days = [
        *[f"2024-05-{d:02d}" for d in range(6, 16)],
        *[f"2024-06-{d:02d}" for d in range(3, 13)],
        *[f"2024-07-{d:02d}" for d in range(1, 11)],
        *[f"2024-08-{d:02d}" for d in range(1, 11)],
    ]
    panel_root, bridge_root = _build_synthetic_local_world(tmp_path, days=e2e_days, n_stocks=16, seed=1717)
    d_list, read_triad, dp_idx, ref_dc, ind_list = w2_mod._make_local_panel_provider(
        panel_root=panel_root, bridge_root=bridge_root, max_date=DEV_MAX_DATE,
    )
    bundle = build_wave2_compact_bundle(
        days=d_list, read_day_triad=read_triad, daily_priors=dp_idx,
        ref_by_dc=ref_dc, ind_list=ind_list, n_io_workers=1,
    )
    book = BookDepthTable.from_mapping({"00": {"09:35": 3.0}, "300": {"09:35": 5.0}})
    out_e2e = run_wave2_synthesis_on_dataset(
        bundle, book_depth=book, horizons_subset=("3m", "5m"),
        max_horizon_workers=1, n_fold_workers=4, run_ablation_ladder=True, run_factor_screen=False,
    )
    assert out_e2e["static_med_sd_cache_wall_s"] >= 0.0
    st5 = out_e2e["horizons"]["5m"]["stage_timings_s"]
    assert "med_sd_pre" in st5 and st5["med_sd_pre"] >= 0.0
    assert st5["f5_sparse_buy_rows"] == 0 and st5["f5_sparse_sell_rows"] == 0  # 合成世界无锁死行 -> 100% 跳过!


# =============================================================================
# 18. 平仓锁死位方向性反例单测：多单涨停止盈/薄买盘顺延 + 空单跌停止盈/薄卖盘顺延 + U3 扫单均值防污染
# =============================================================================

def test_18_exit_lock_flags_limit_profit_and_thin_book_deferral(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research.t0_wave2.dual_base_synthesis_v1 as w2_mod

    # (a) U3 事前平仓扫单表：多单平仓（卖出）受 exit_next_sell_locked 过滤，空单平仓（买入）受 exit_next_buy_locked 过滤，
    #     0.0 锁死哨兵严禁混入对应侧扫单均值，涨停/跌停厚对手盘样本必须保留
    book = BookDepthTable.from_mapping({"00": {"09:35": 3.0}, "300": {"09:35": 5.0}})
    n_normal, n_lim_up, n_thin_bid = 40, 30, 30
    n = n_normal + n_lim_up + n_thin_bid
    d_idx = (np.arange(n, dtype=np.int16) % 10)
    m_idx = d_idx.astype(np.int32)
    board = np.full(n, 2, dtype=np.uint8)
    slot = np.ones(n, dtype=np.uint8)
    valid = np.ones(n, dtype=bool)
    ex_nx_buy_lock = np.zeros(n, dtype=bool)
    ex_nx_sell_lock = np.zeros(n, dtype=bool)
    ex_nx_sell_sw = np.full(n, 6.0, dtype=np.float64)
    ex_nx_buy_sw = np.full(n, 4.0, dtype=np.float64)

    # 涨停封板：卖盘 Ask 锁死 (buy_lock=True, buy_sw=0.0 哨兵)，买盘 Bid 极厚 (sell_lock=False, sell_sw=6.0 有效!)
    s1 = slice(n_normal, n_normal + n_lim_up)
    ex_nx_buy_lock[s1] = True
    ex_nx_buy_sw[s1] = 0.0

    # 买十档 <10万 枯竭：买盘 Bid 锁死 (sell_lock=True, sell_sw=0.0 哨兵)，卖盘 Ask 有效 (buy_lock=False, buy_sw=4.0 有效!)
    s2 = slice(n_normal + n_lim_up, n)
    ex_nx_sell_lock[s2] = True
    ex_nx_sell_sw[s2] = 0.0

    ct = compute_ex_ante_roundtrip_cost_tables(
        day_idx=d_idx, mat_day_both=m_idx, market_board=board, slot_id=slot, base_valid_mask=valid,
        entry_next_buy_locked=np.zeros(n, dtype=bool), entry_next_sell_locked=np.zeros(n, dtype=bool),
        entry_buy_sweep_extra_bp=np.full(n, 2.0), entry_sell_sweep_extra_bp=np.full(n, 2.0),
        exit_next_bid1=np.full(n, 9.99), exit_next_ask1=np.full(n, 10.01),
        exit_next_buy_locked=ex_nx_buy_lock, exit_next_sell_locked=ex_nx_sell_lock,
        exit_next_buy_sweep_extra_bp=ex_nx_buy_sw, exit_next_sell_sweep_extra_bp=ex_nx_sell_sw,
        horizon_idx=1, book_depth=book, fold_first_day_indices=[12], n_slots=18, min_obs=20,
    )[12]
    assert abs(ct["exit_sweep_buy_bp"][2, 1] - 6.0) < 1e-10
    assert abs(ct["exit_sweep_sell_bp"][2, 1] - 4.0) < 1e-10

    # (b) 端到端反例验证（覆盖 buy_f5_def / sell_f5_def、need_f5_b/s、ex_nx_b/s_imm 与 _rows_to_signal_events 全部 5 处）
    days = [
        *[f"2024-05-{d:02d}" for d in range(6, 16)],
        *[f"2024-06-{d:02d}" for d in range(3, 13)],
        *[f"2024-07-{d:02d}" for d in range(1, 7)],
    ]
    panel_root, bridge_root = _build_synthetic_local_world(tmp_path, days=days, n_stocks=16, seed=1818)
    d_list, read_triad, dp_idx, ref_dc, ind_list = w2_mod._make_local_panel_provider(
        panel_root=panel_root, bridge_root=bridge_root, max_date=DEV_MAX_DATE,
    )
    base_bundle = build_wave2_compact_bundle(
        days=d_list, read_day_triad=read_triad, daily_priors=dp_idx,
        ref_by_dc=ref_dc, ind_list=ind_list, n_io_workers=1,
    )

    h_i = HORIZON_NAMES_V2.index("5m")
    oof_day_lo = d_list.index("2024-07-01")
    oof_day_hi = d_list.index("2024-07-05")

    def _clone_bundle_with_scenario(scenario: str) -> Any:
        data_c = {k: v.copy() for k, v in base_bundle.data.items()}
        ckpt_b = base_bundle.ckpt_bid1.copy()
        ckpt_a = base_bundle.ckpt_ask1.copy()
        d_arr = data_c["day_idx"]
        c_arr = data_c["code_id"]
        pre_mid = 0.5 * (data_c["pre_bid1"].astype(np.float64) + data_c["pre_ask1"].astype(np.float64))

        # 偶数 code_id 为多头目标，奇数 code_id 为空头目标；仅在非最后一日的 OOF 及预热抽样日注入极端场景
        is_long_target = (c_arr % 2) == 0
        is_short_target = ~is_long_target
        target_days = (d_arr == 5) | ((d_arr >= oof_day_lo) & (d_arr <= oof_day_hi))

        data_c["exit_lock_flags"][:] = 0
        if scenario == "limit_profit":
            # 反例 1a：多单平仓遇涨停 (exit_next_buy_bit=1, exit_next_sell_bit=0, exit_next_bid1=涨停价)
            # 反例 1b（空单对称）：空单平仓遇跌停 (exit_next_buy_bit=0, exit_next_sell_bit=1, exit_next_ask1=跌停价)
            m_b = target_days & is_long_target
            lim_up = (pre_mid[m_b] * 1.10).astype(np.float32)
            data_c["exit_5m_bid1"][m_b] = lim_up
            data_c["exit_5m_ask1"][m_b] = 0.0
            data_c["exit_5m_next_bid1"][m_b] = lim_up
            data_c["exit_5m_next_ask1"][m_b] = 0.0
            data_c["exit_5m_next_sell_sweep_extra_bp"][m_b] = 1.0
            data_c["exit_5m_next_buy_sweep_extra_bp"][m_b] = 0.0
            data_c["exit_lock_flags"][m_b] |= (exit_next_buy_bit(h_i) | exit_1m_buy_bit(h_i))

            m_s = target_days & is_short_target
            lim_dn = (pre_mid[m_s] * 0.90).astype(np.float32)
            data_c["exit_5m_bid1"][m_s] = 0.0
            data_c["exit_5m_ask1"][m_s] = lim_dn
            data_c["exit_5m_next_bid1"][m_s] = 0.0
            data_c["exit_5m_next_ask1"][m_s] = lim_dn
            data_c["exit_5m_next_buy_sweep_extra_bp"][m_s] = 1.0
            data_c["exit_5m_next_sell_sweep_extra_bp"][m_s] = 0.0
            data_c["exit_lock_flags"][m_s] |= (exit_next_sell_bit(h_i) | exit_1m_sell_bit(h_i))
        elif scenario == "thin_book_defer":
            # 反例 2a：多单平仓遇买十档 <10万 枯竭 (exit_next_buy_bit=0, exit_next_sell_bit=1, exit_next_bid1>0, sweep=0.0 哨兵)
            # 反例 2b（空单对称）：空单平仓遇卖十档 <10万 枯竭 (exit_next_buy_bit=1, exit_next_sell_bit=0, exit_next_ask1>0, sweep=0.0 哨兵)
            m_b = target_days & is_long_target
            data_c["exit_5m_bid1"][m_b] = (pre_mid[m_b] * 1.02).astype(np.float32)
            data_c["exit_5m_ask1"][m_b] = (pre_mid[m_b] * 1.021).astype(np.float32)
            data_c["exit_5m_next_bid1"][m_b] = (pre_mid[m_b] * 1.02).astype(np.float32)
            data_c["exit_5m_next_ask1"][m_b] = (pre_mid[m_b] * 1.021).astype(np.float32)
            data_c["exit_5m_next_sell_sweep_extra_bp"][m_b] = 0.0
            data_c["exit_5m_next_buy_sweep_extra_bp"][m_b] = 2.0
            data_c["exit_lock_flags"][m_b] |= exit_next_sell_bit(h_i)

            m_s = target_days & is_short_target
            data_c["exit_5m_bid1"][m_s] = (pre_mid[m_s] * 0.979).astype(np.float32)
            data_c["exit_5m_ask1"][m_s] = (pre_mid[m_s] * 0.98).astype(np.float32)
            data_c["exit_5m_next_bid1"][m_s] = (pre_mid[m_s] * 0.979).astype(np.float32)
            data_c["exit_5m_next_ask1"][m_s] = (pre_mid[m_s] * 0.98).astype(np.float32)
            data_c["exit_5m_next_buy_sweep_extra_bp"][m_s] = 0.0
            data_c["exit_5m_next_sell_sweep_extra_bp"][m_s] = 2.0
            data_c["exit_lock_flags"][m_s] |= exit_next_buy_bit(h_i)

            # 令后续 F5 顺延成交价显著劣于当日价，便于区分真实 F5 顺延 vs 误判白嫖
            ckpt_b[oof_day_lo:, :, 0::2] *= 0.90
            ckpt_a[oof_day_lo:, :, 1::2] *= 1.10

        return w2_mod.Wave2CompactBundle(
            days=base_bundle.days,
            oof_dates=base_bundle.oof_dates,
            all_codes=base_bundle.all_codes,
            data=data_c,
            ckpt_times_ns=base_bundle.ckpt_times_ns,
            ckpt_bid1=ckpt_b,
            ckpt_ask1=ckpt_a,
            ckpt_halted=base_bundle.ckpt_halted.copy(),
            cum_adj=base_bundle.cum_adj.copy(),
            terminal_mark=base_bundle.terminal_mark.copy(),
            prior_liq=base_bundle.prior_liq.copy(),
            load_wall_s=0.0,
            bridge_align_summary=dict(base_bundle.bridge_align_summary),
        )

    def _run_and_capture(scenario: str) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
        b_scen = _clone_bundle_with_scenario(scenario)
        captured: dict[str, np.ndarray] = {}
        orig_fit = w2_mod.fit_predict_wave2_dual_arm_fold

        def _spy_fit(*args: Any, **kwargs: Any) -> Any:
            if "buy_f5_def" not in captured:
                captured["buy_f5_def"] = np.asarray(kwargs["buy_f5_def"], dtype=bool).copy()
                captured["sell_f5_def"] = np.asarray(kwargs["sell_f5_def"], dtype=bool).copy()
            # 返回确定性强信号：偶数股高正分（必选 BUY），奇数股高负分（必选 SELL），确保两类目标均在 OOF 触发成交
            te_idx = kwargs["te_idx"]
            c_te = b_scen.data["code_id"][te_idx]
            d_te = b_scen.data["day_idx"][te_idx]
            sig = np.where((d_te >= oof_day_lo) & (d_te <= oof_day_hi), np.where((c_te % 2) == 0, 4.0, -4.0), 0.0)
            z0 = np.zeros(len(te_idx), dtype=np.float64)
            fa_dummy = {"tree_input_n_features_in": 1, "disallowed_feature_splits": 0}
            return sig, sig, z0, z0, z0, z0, 0.0, 0.0, fa_dummy, fa_dummy, {}

        def _passthrough_pava(**kwargs: Any) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
            raw_s = np.nan_to_num(kwargs["raw_score"], nan=0.0)
            return raw_s.copy(), raw_s.copy(), {"bypassed_for_test": True}

        with monkeypatch.context() as mp:
            mp.setattr(w2_mod, "fit_predict_wave2_dual_arm_fold", _spy_fit)
            mp.setattr(w2_mod, "calibrate_monthly_fold_pava_lcb", _passthrough_pava)
            out = run_wave2_synthesis_on_dataset(
                b_scen, book_depth=book, horizons_subset=("5m",),
                max_horizon_workers=1, n_fold_workers=1,
                run_ablation_ladder=False, run_factor_screen=False,
            )
        return out, captured

    # 断言场景 1：多单涨停 & 空单跌停必须按涨跌停价即时成交 (f5_deferred_count==0) 且不进入对应侧 Hazard 正类
    out_lim, cap_lim = _run_and_capture("limit_profit")
    d5_mask = base_bundle.data["day_idx"] == 5
    long_d5 = d5_mask & ((base_bundle.data["code_id"] % 2) == 0)
    short_d5 = d5_mask & ((base_bundle.data["code_id"] % 2) == 1)
    assert not np.any(cap_lim["buy_f5_def"][long_d5]), "多单平仓涨停不得计入 buy_f5_def 正类"
    assert np.all(cap_lim["sell_f5_def"][long_d5]), "涨停无卖盘必须计入空单平仓 sell_f5_def 正类"
    assert not np.any(cap_lim["sell_f5_def"][short_d5]), "空单平仓跌停不得计入 sell_f5_def 正类"
    assert np.all(cap_lim["buy_f5_def"][short_d5]), "跌停无买盘必须计入多单平仓 buy_f5_def 正类"

    anc_lim = out_lim["horizons"]["5m"]["modes"]["stage3_100k_compromise"]["arm_w0"]["causal_next_snap_taker"]
    assert anc_lim["filled_trades"] > 0
    assert anc_lim["active_days"] == 5
    assert anc_lim["by_side"]["buy"]["filled_trades"] > 0
    assert anc_lim["by_side"]["sell"]["filled_trades"] > 0
    assert anc_lim["f5_deferred_count"] == 0, "多单涨停与空单跌停平仓必须即时成交，严禁打入 F5"
    # 6 个 OOF 日中有 5 日活跃（多单 +10% 约 +1000bp、空单 -10% 约 +1111bp），活跃日均值 > 1000bp、全 6 日均值约 +867bp
    assert anc_lim["net_bp"] > 800.0 and (anc_lim["net_bp"] * 6.0 / 5.0) > 1000.0, (
        f"涨跌停即时止盈活跃日均值应 >1000 bp，实得全 6 日均值 {anc_lim['net_bp']}"
    )

    # 断言场景 2：多单买十档 <10万 枯竭 & 空单卖十档 <10万 枯竭必须转入 F5 顺延并计入对应侧 Hazard 正类
    out_thin, cap_thin = _run_and_capture("thin_book_defer")
    assert np.all(cap_thin["buy_f5_def"][long_d5]), "多单平仓买十档枯竭必须计入 buy_f5_def 正类"
    assert not np.any(cap_thin["sell_f5_def"][long_d5]), "买十档枯竭时卖盘正常，不得污染 sell_f5_def"
    assert np.all(cap_thin["sell_f5_def"][short_d5]), "空单平仓卖十档枯竭必须计入 sell_f5_def 正类"
    assert not np.any(cap_thin["buy_f5_def"][short_d5]), "卖十档枯竭时买盘正常，不得污染 buy_f5_def"

    anc_thin = out_thin["horizons"]["5m"]["modes"]["stage3_100k_compromise"]["arm_w0"]["causal_next_snap_taker"]
    assert anc_thin["filled_trades"] > 0
    assert anc_thin["f5_deferred_count"] == anc_thin["filled_trades"], "薄十档枯竭平仓必须 100% 转入 F5 顺延"
    assert anc_thin["net_bp"] < -500.0, f"F5 顺延应反映次日大幅回撤而非白嫖当日价，实得 {anc_thin['net_bp']}"


# =============================================================================
# 19. 平仓回执窗 [t_exit, t_exit + 60s] 因果隔离单测（零 3s 平仓前视 + 冻结内核 blocked_overlap == 0）
# =============================================================================

def test_19_exit_ack_60s_window_zero_lookahead(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research.t0_wave2.dual_base_synthesis_v1 as w2_mod

    days = [
        *[f"2024-05-{d:02d}" for d in range(6, 16)],
        *[f"2024-06-{d:02d}" for d in range(3, 13)],
        *[f"2024-07-{d:02d}" for d in range(1, 5)],
    ]
    panel_root, bridge_root = _build_synthetic_local_world(tmp_path, days=days, n_stocks=12, seed=1919)
    d_list, read_triad, dp_idx, ref_dc, ind_list = w2_mod._make_local_panel_provider(
        panel_root=panel_root, bridge_root=bridge_root, max_date=DEV_MAX_DATE,
    )
    bundle_imm = build_wave2_compact_bundle(
        days=d_list, read_day_triad=read_triad, daily_priors=dp_idx,
        ref_by_dc=ref_dc, ind_list=ind_list, n_io_workers=1,
    )
    h_i = HORIZON_NAMES_V2.index("5m")
    oof_d0 = d_list.index("2024-07-01")
    t_0935 = DECISION_CUTOFFS_NS_V2[1]          # 09:35:00 -> 5m t_exit = 09:40:00
    t_in_ack = t_0935 + 5 * MINUTE_NS + 30 * SECOND_NS  # 09:40:30，落在 (t_exit, t_exit + 60s] 回执窗内!

    # 将 OOF 首日的唤醒行时间挪至 09:40:30（正好在 09:35:00 开仓的 5m 平仓 60s 回执窗内）
    wake_oof_d0 = (bundle_imm.data["day_idx"] == oof_d0) & (bundle_imm.data["trigger_kind"] == 1)
    assert np.any(wake_oof_d0)
    bundle_imm.data["decision_at_ns"][wake_oof_d0] = t_in_ack
    bundle_imm.data["avail_ns"][wake_oof_d0] = t_in_ack - SECOND_NS
    bundle_imm.data["entry_next_avail_ns"][wake_oof_d0] = t_in_ack + 3 * SECOND_NS

    # 构造对照世界：仅在 09:35:00 行上把 t_exit+3s 平仓改为锁死顺延 F5
    data_def = {k: v.copy() for k, v in bundle_imm.data.items()}
    at_0935_d0 = (data_def["day_idx"] == oof_d0) & (data_def["decision_at_ns"] == t_0935)
    data_def["exit_lock_flags"][at_0935_d0] |= (exit_next_buy_bit(h_i) | exit_next_sell_bit(h_i))
    bundle_def = w2_mod.Wave2CompactBundle(
        days=bundle_imm.days, oof_dates=bundle_imm.oof_dates, all_codes=bundle_imm.all_codes,
        data=data_def, ckpt_times_ns=bundle_imm.ckpt_times_ns,
        ckpt_bid1=bundle_imm.ckpt_bid1.copy(), ckpt_ask1=bundle_imm.ckpt_ask1.copy(),
        ckpt_halted=bundle_imm.ckpt_halted.copy(), cum_adj=bundle_imm.cum_adj.copy(),
        terminal_mark=bundle_imm.terminal_mark.copy(), prior_liq=bundle_imm.prior_liq.copy(),
        load_wall_s=0.0, bridge_align_summary=dict(bundle_imm.bridge_align_summary),
    )

    book = BookDepthTable.from_mapping({"00": {"09:35": 3.0}, "300": {"09:35": 5.0}})

    def _run_world(b_obj: Any) -> tuple[dict[str, Any], list[int]]:
        selected_at_ack_window: list[int] = []
        orig_select = w2_mod.select_u4_beta_paired_events

        def _spy_select(*args: Any, **kwargs: Any) -> Any:
            r_sel, b_sel, s_sel, aud = orig_select(*args, **kwargs)
            if len(r_sel) > 0:
                hit = r_sel[
                    (b_obj.data["day_idx"][r_sel] == oof_d0)
                    & (b_obj.data["decision_at_ns"][r_sel] == t_in_ack)
                ]
                selected_at_ack_window.extend(hit.tolist())
            return r_sel, b_sel, s_sel, aud

        def _spy_fit(*args: Any, **kwargs: Any) -> Any:
            te_idx = kwargs["te_idx"]
            c_te = b_obj.data["code_id"][te_idx]
            d_te = b_obj.data["day_idx"][te_idx]
            sig = np.where(d_te == oof_d0, np.where((c_te % 2) == 0, 4.0, -4.0), 0.0)
            z0 = np.zeros(len(te_idx), dtype=np.float64)
            return sig, sig, z0, z0, z0, z0, 0.0, 0.0, {"disallowed_feature_splits": 0}, {"disallowed_feature_splits": 0}, {}

        def _passthrough_pava(**kwargs: Any) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
            raw_s = np.nan_to_num(kwargs["raw_score"], nan=0.0)
            return raw_s.copy(), raw_s.copy(), {"bypassed_for_test": True}

        with monkeypatch.context() as mp:
            mp.setattr(w2_mod, "select_u4_beta_paired_events", _spy_select)
            mp.setattr(w2_mod, "fit_predict_wave2_dual_arm_fold", _spy_fit)
            mp.setattr(w2_mod, "calibrate_monthly_fold_pava_lcb", _passthrough_pava)
            out = run_wave2_synthesis_on_dataset(
                b_obj, book_depth=book, horizons_subset=("5m",),
                max_horizon_workers=1, n_fold_workers=1,
                run_ablation_ladder=False, run_factor_screen=False,
            )
        return out, selected_at_ack_window

    out_imm, hit_imm = _run_world(bundle_imm)
    out_def, hit_def = _run_world(bundle_def)

    # 在 [t_exit, t_exit + 60s] (09:40:30) 窗口内，无论 09:40:03 是否即时平仓，原在途标的均保持锁定（零前视）
    assert hit_imm == [] and hit_def == []
    assert out_imm["horizons"]["5m"]["modes"]["stage3_100k_compromise"]["arm_w0"]["causal_next_snap_taker"]["blocked_overlap_count"] == 0
    assert out_def["horizons"]["5m"]["modes"]["stage3_100k_compromise"]["arm_w0"]["causal_next_snap_taker"]["blocked_overlap_count"] == 0


# =============================================================================
# 20. 空网格槽 (l2_src_valid == 0) L2 严格置 NaN 与 by_trigger_kind 拆分核验
# =============================================================================

def test_20_empty_l2_grid_slots_strict_nan_and_by_trigger_kind_split(tmp_path: Path) -> None:
    import research.t0_wave2.dual_base_synthesis_v1 as w2_mod

    days = ["2024-07-01", "2024-07-02"]
    panel_root, bridge_root = _build_synthetic_local_world(tmp_path, days=days, n_stocks=8, seed=2020)

    # 将首日一半 L2 网格槽改写为 valid_mask=0 且写入非零伪值（0.0 / 99.5），核验加载后全部严格保持 NaN
    l2_p = panel_root / "cutoff_l2" / "2024-07-01.parquet"
    t2 = DevSealedCatalog(max_date=DEV_MAX_DATE).read_parquet(l2_p, partition_date="2024-07-01", date_col="date")
    n2 = len(t2)
    vm = np.ones(n2, dtype=np.uint8)
    vm[::2] = 0
    cols = {name: t2.column(name) for name in t2.column_names}
    cols["valid_mask"] = pa.array(vm)
    for j, f_col in enumerate(CUTOFF_L2_FEATURE_COLS):
        arr = t2.column(f_col).to_numpy(zero_copy_only=False).astype(np.float32).copy()
        arr[::2] = np.float32(0.0 if j == 0 else 99.5)
        cols[f_col] = pa.array(arr)
    pq.write_table(pa.table(cols), l2_p, write_statistics=True)

    d_list, read_triad, dp_idx, ref_dc, ind_list = w2_mod._make_local_panel_provider(
        panel_root=panel_root, bridge_root=bridge_root, max_date=DEV_MAX_DATE,
    )
    bundle = build_wave2_compact_bundle(
        days=d_list, read_day_triad=read_triad, daily_priors=dp_idx,
        ref_by_dc=ref_dc, ind_list=ind_list, n_io_workers=1,
    )
    empty_grid_mask = (bundle.data["day_idx"] == 0) & (bundle.data["trigger_kind"] == 0) & (bundle.data["l2_valid"] == 0)
    valid_grid_mask = (bundle.data["day_idx"] == 0) & (bundle.data["trigger_kind"] == 0) & (bundle.data["l2_valid"] > 0)
    wake_mask = bundle.data["trigger_kind"] != 0
    assert np.any(empty_grid_mask) and np.any(valid_grid_mask) and np.any(wake_mask)
    assert np.all(np.isnan(bundle.data["l2_X"][empty_grid_mask]))
    assert np.all(np.isnan(bundle.data["l2_X"][wake_mask]))
    assert np.all(np.isfinite(bundle.data["l2_X"][valid_grid_mask]))

    # 校验 extract_by_trigger_kind_summary 精确拆分 grid18_only 与 u2_confirmed_wakeup_only
    book = BookDepthTable.from_mapping({"00": {"09:35": 0.0}, "300": {"09:35": 0.0}})
    t_g = DECISION_CUTOFFS_NS_V2[1]
    t_w = t_g + 90 * SECOND_NS
    evs = [
        SignalEvent(
            date="2024-07-01", code="000001", side="buy", score=30.0,
            max_feature_available_at_ns=t_g - SECOND_NS, decision_at_ns=t_g,
            exec_window_start_ns=t_g + 1, exec_window_end_ns=t_g + 60 * SECOND_NS,
            exit_decision_at_ns=exit_decision_ns_v2(t_g, 1),
            pre_bid1=10.0, pre_ask1=10.0, prior_20d_3m_turnover_median_rmb=5_000_000.0,
            pre_halted=False, board="00", exit_bid1=10.06, exit_ask1=10.06, exit_halted=False,
            next_snap_avail_ns=t_g + 3 * SECOND_NS, next_snap_bid1=10.0, next_snap_ask1=10.0,
            next_snap_locked=False, entry_book_sweep_extra_bp=0.0, exit_book_sweep_extra_bp=0.0,
        ),
        SignalEvent(
            date="2024-07-01", code="000002", side="sell", score=28.0,
            max_feature_available_at_ns=t_w - SECOND_NS, decision_at_ns=t_w,
            exec_window_start_ns=t_w + 1, exec_window_end_ns=t_w + 60 * SECOND_NS,
            exit_decision_at_ns=exit_decision_ns_v2(t_w, 1),
            pre_bid1=10.0, pre_ask1=10.0, prior_20d_3m_turnover_median_rmb=5_000_000.0,
            pre_halted=False, board="00", exit_bid1=9.96, exit_ask1=9.96, exit_halted=False,
            next_snap_avail_ns=t_w + 3 * SECOND_NS, next_snap_bid1=10.0, next_snap_ask1=10.0,
            next_snap_locked=False, entry_book_sweep_extra_bp=0.0, exit_book_sweep_extra_bp=0.0,
        ),
    ]
    full_rep = evaluate_dual_anchor(evs, oof_dates=("2024-07-01", "2024-07-02"), book_depth=book, position_mode="stage3_100k_compromise")
    btk = extract_by_trigger_kind_summary(
        events_next_snap=evs,
        is_grid_flags=np.array([True, False], dtype=bool),
        full_report=full_rep,
        book_depth=book,
    )
    assert btk["grid18_only"]["filled_trades"] == 1
    assert btk["u2_confirmed_wakeup_only"]["filled_trades"] == 1
    assert btk["sum_check_filled_trades_diff"] == 0
    assert abs(btk["sum_check_account_daily_mean_bp_diff"]) < 1e-10
    assert_zero_security_codes(btk)


# =============================================================================
# 21. wenjie 绕过 s3fs FUSE 经 PayloadNativeS3 + DevSealedCatalog.read_parquet_bytes 内存直读桥接包
# =============================================================================

def test_21_wenjie_native_s3_bridge_reader_bypass_fuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s3_prefix = "outputs/sirui/imported/wangly/t0fp-wave2/track-c-xshe-clean-bridge-20261223"
    wenjie_mount_path = Path(f"/home/wenjie/hdd-store/{s3_prefix}")
    assert extract_wenjie_hdd_store_s3_prefix(wenjie_mount_path) == s3_prefix
    assert extract_wenjie_hdd_store_s3_prefix(tmp_path / "local_bridge") is None

    days = ["2024-07-01", "2024-07-02"]
    _, local_bridge = _build_synthetic_local_world(tmp_path, days=days, n_stocks=6, seed=2121)

    objects: dict[str, bytes] = {
        f"{s3_prefix}/daily_priors.parquet": (local_bridge / "daily_priors.parquet").read_bytes(),
        **{
            f"{s3_prefix}/minute_features/{d}.parquet": (local_bridge / "minute_features" / f"{d}.parquet").read_bytes()
            for d in days
        },
    }

    class _FakeNativeS3:
        def __init__(self, objs: dict[str, bytes]) -> None:
            self.objs = objs
            self.get_calls: list[str] = []
            self.list_calls: list[str] = []

        def get(self, key: str) -> bytes | None:
            self.get_calls.append(key)
            return self.objs.get(key)

        def list_level(self, prefix: str, limit: int = 1000) -> tuple[list[str], list[str], bool]:
            self.list_calls.append(prefix)
            matched = sorted(k for k in self.objs if k.startswith(prefix) and "/" not in k[len(prefix):])
            return matched, [], True

    fake_s3 = _FakeNativeS3(objects)
    reader = TrackCBridgeReader(wenjie_mount_path, s3_store=fake_s3)
    assert reader.uses_native_s3 is True

    # 强制禁止任何 Path.glob 调用，确保完全绕开 s3fs FUSE 遍历
    def _forbid_glob(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("wenjie NativeS3 模式下严禁对 /home/wenjie/hdd-store 调用 glob")

    with monkeypatch.context() as mp:
        mp.setattr(Path, "glob", _forbid_glob)
        dp_idx = reader.load_daily_priors()
        mf_days = reader.list_minute_feature_days()
        tbl_0 = reader.load_minute_features_day(mf_days[0])
        tbl_1 = reader.load_minute_features_day(mf_days[-1])

    assert dp_idx.unique_days == 2
    assert dp_idx.total_rows == 12
    assert mf_days == days
    assert len(tbl_0) > 0 and len(tbl_1) > 0
    assert f"{s3_prefix}/daily_priors.parquet" in fake_s3.get_calls
    assert f"{s3_prefix}/minute_features/" in fake_s3.list_calls
    assert f"{s3_prefix}/minute_features/2024-07-01.parquet" in fake_s3.get_calls

    # 验证盲测期越界日期 (>2025-09-30) 在 NativeS3 字节直读路径下同样被 DevSealedCatalog 硬拦截
    bad_dp_path = tmp_path / "bad_dp.parquet"
    pq.write_table(
        pa.table({"date": ["2025-10-08"], "code": ["000001"], **{c: [1.0] for c in BRIDGE_DAILY_PRIOR_ALL_COLS}}),
        bad_dp_path,
        write_statistics=True,
    )
    bad_s3 = _FakeNativeS3({f"{s3_prefix}/daily_priors.parquet": bad_dp_path.read_bytes()})
    bad_reader = TrackCBridgeReader(wenjie_mount_path, s3_store=bad_s3)
    with pytest.raises(CatalogBoundaryError):
        bad_reader.load_daily_priors()
