"""轨道 B（wenjie 双市）按月折 <first_day_k 事前准入、v2 个股波动率+1分钱Tick地板+Hazard+Ridge/浅树对称实证引擎。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
import json
import math
from pathlib import Path
import time
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd
from scipy.stats import norm, rankdata
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression

from research.t0_eval_fixture import dev_catalog, wave_spec_schema
from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
    scan_ast_raw_parquet_violations,
)
from research.t0_eval_fixture.eval_kernel import (
    BookDepthTable,
    DualAnchorReport,
    SignalEvent,
    TrialLedger,
    _barra_residualize_section,
    assert_causal_invariance,
    assert_individual_vol_scaling,
    assert_symmetric_arm_gating,
    compare_dual_anchor_reports,
    compute_stock_ex_ante_vol_bp,
    eval_kernel_sha256,
    evaluate_dual_anchor,
    paired_daily_hac,
    restore_stock_net_edge_bp,
)
from research.t0_eval_fixture.execution import FEE_BP
from research.t0_eval_fixture.factor_factory import (
    FactorScreenLedger,
    benjamini_hochberg_fdr,
    evaluate_orthogonal_factor_batch,
)
from research.t0_eval_fixture.gates import OOF
from research.t0_eval_fixture.wave_spec_schema import WaveSpec, load_and_validate_wave_spec
from research.t0_wave1_xshg.features_and_models import (
    SSE340_ARM1B_AVAILABLE_AT_NS,
    SSE340_COLLECTION_SHA,
    WENJIE_MOUNT,
    WENJIE_SSE340_COLLECTION,
    build_f5_forward_checkpoint_tables,
    compute_causal_sector_peer_ret_1m,
    compute_decayed_sse340_prior,
    load_sse340_dev_factor_cube,
    lookup_f5_settlement,
    make_wenjie_s3_byte_reader,
)
from research.t0_wave1_xshg.panel_runner import PROBES, PayloadNativeS3
from research.t0_wave1_xshg.panel_schema import (
    CAUSAL_SNAPSHOT_FEATURE_COLS as XSHG_V1_SNAP_COLS,
    DECISION_CUTOFFS_NS as XSHG_V1_CUTOFFS_NS,
    FLAG_BOOK_VALID as V1_FLAG_BOOK_VALID,
    FLAG_ENTRY_1M_BUY_LOCKED as V1_FLAG_ENTRY_1M_BUY_LOCKED,
    FLAG_ENTRY_1M_SELL_LOCKED as V1_FLAG_ENTRY_1M_SELL_LOCKED,
    FLAG_IS_ST as V1_FLAG_IS_ST,
    FLAG_L1_HALTED as V1_FLAG_L1_HALTED,
    HORIZON_NAMES as XSHG_V1_HORIZON_NAMES,
    exit_decision_ns as exit_decision_ns_v1,
    read_panel_parquet_bytes as read_xshg_v1_parquet_bytes,
)
from .panel_v2_schema import (
    AUCTION_TWO_SEG_COLS,
    BASE_SNAPSHOT_V2_COLS,
    BOARD_CODES_V2,
    CUTOFF_L2_FEATURE_COLS,
    DECISION_CUTOFFS_HHMM_V2,
    DECISION_CUTOFFS_NS_V2,
    ETF_159_LEAD_COLS,
    FLAG_BOOK_VALID,
    FLAG_ENTRY_1M_BUY_LOCKED,
    FLAG_ENTRY_1M_SELL_LOCKED,
    FLAG_ENTRY_NEXT_BUY_LOCKED,
    FLAG_ENTRY_NEXT_SELL_LOCKED,
    FLAG_IS_ST,
    FLAG_L1_HALTED,
    HORIZON_NAMES_V2,
    MINUTE_NS,
    NO_LIMIT_DIST_BP,
    PM_AUCTION_NS,
    PM_EXIT_SESS_NS,
    SECOND_NS,
    exit_1m_buy_bit,
    exit_1m_sell_bit,
    exit_decision_ns_v2,
    exit_next_buy_bit,
    exit_next_sell_bit,
    read_sealed_parquet_bytes,
)
from .xshe_panel_runner import (
    XSHE_L2_S3_PREFIX,
    XSHE_PANEL_S3_PREFIX,
    XSHG_SEALED_PREFIX,
    verify_xshg_sealed_prefix_immutable,
)

# 冻结 v2 文件精确 SHA-256 校验值（A11 硬断言）
EXPECTED_V2_KERNEL_SHA256 = "1728417014945be80085d13959eeef0c4a22d1ad7d0b2bd494bb50e7fac43ff0"
EXPECTED_V2_DEV_CATALOG_SHA256 = "a98f634ab1449a8e4e185d0d2b67e40e85229e21d5177f053a64e668e4885d4b"
EXPECTED_V2_WAVE_SPEC_SHA256 = "89dd32f37ef3ce0f15505067f18adf17671be6c3b582fa4414f8b3085811d279"
EXPECTED_BOOK_SHA256 = "de830979fc4de7cbc0f0aca21ed5be1f1572a8b37e95f26b6cc93056e6540682"

TRACK_B_SYMMETRIC_GATING: dict[str, Any] = {
    "calibration": "separate_grid_wakeup_causal_online_pava",
    "model_family": "ridge_plus_shallow_hgb_residual",
    "require_positive_edge": True,
    "min_net_edge_bp": 0.0,
    "vol_scaling": "individual_stock_ex_ante_vol_20d_grid_anchored_with_1cent_tick_floor",
    "hazard_penalty_enabled": True,
    "max_spread_bp_main": 35.0,
    "max_spread_bp_growth": 55.0,
    "same_stock_same_timestamp_tiebreak": "higher_net_edge_side_only",
}

DERIVED_V2_FEATURE_COLS: tuple[str, ...] = (
    "min_tick_spread_burden_ratio",
    "late_pm_1435_1450_book_imbalance",
    "signed_dist_to_adverse_limit_vol_units",
)

XSHE_CANDIDATE_INCREMENTAL_COLS: tuple[str, ...] = (
    *AUCTION_TWO_SEG_COLS,
    *ETF_159_LEAD_COLS,
    *CUTOFF_L2_FEATURE_COLS,
    *DERIVED_V2_FEATURE_COLS,
)

BARRA_STYLE_COLS: tuple[str, ...] = (
    "liquidity",
    "leverage",
    "earnings_variability",
    "earnings_quality",
    "profitability",
    "investment_quality",
    "book_to_price",
    "earnings_yield",
    "longterm_reversal",
    "growth",
    "momentum",
    "mid_cap",
    "size",
    "beta",
    "residual_volatility",
    "dividend_yield",
    "comovement",
)


def _encode_json(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def verify_track_b_frozen_contracts(
    spec_path: str | Path,
    book_json_path: str | Path,
) -> tuple[WaveSpec, BookDepthTable, str]:
    """A11 硬断言：核验 v2 冻结三文件 SHA-256、AST 零裸读 Parquet 与 Track B 规格卡。"""
    k_sha = eval_kernel_sha256()
    if k_sha != EXPECTED_V2_KERNEL_SHA256:
        raise RuntimeError(f"eval_kernel.py SHA-256 漂移: {k_sha} != {EXPECTED_V2_KERNEL_SHA256}")
    c_sha = file_sha256(Path(dev_catalog.__file__).resolve())
    if c_sha != EXPECTED_V2_DEV_CATALOG_SHA256:
        raise RuntimeError(f"dev_catalog.py SHA-256 漂移: {c_sha} != {EXPECTED_V2_DEV_CATALOG_SHA256}")
    w_sha = file_sha256(Path(wave_spec_schema.__file__).resolve())
    if w_sha != EXPECTED_V2_WAVE_SPEC_SHA256:
        raise RuntimeError(f"wave_spec_schema.py SHA-256 漂移: {w_sha} != {EXPECTED_V2_WAVE_SPEC_SHA256}")

    pkg_dir = Path(__file__).resolve().parent
    fixture_dir = Path(dev_catalog.__file__).resolve().parent
    violations = scan_ast_raw_parquet_violations(fixture_dir) + scan_ast_raw_parquet_violations(pkg_dir)
    if violations:
        raise RuntimeError(f"检测到绕过 DevSealedCatalog 的裸 Parquet 调用: {violations}")

    spec = load_and_validate_wave_spec(spec_path, min_expected_trials=4)
    if spec.market != "XSHE" or set(spec.boards) != {"00", "300"} or spec.max_date != DEV_MAX_DATE:
        raise ValueError("Track B 规格卡核心市场/板块/上界校验失败")

    book_p = Path(book_json_path)
    b_sha = file_sha256(book_p)
    if b_sha != EXPECTED_BOOK_SHA256:
        raise RuntimeError(f"book.json SHA-256 漂移: {b_sha} != {EXPECTED_BOOK_SHA256}")
    book_doc = json.loads(book_p.read_text(encoding="utf-8"))
    book_depth = BookDepthTable.from_stage0_book_json(book_doc)
    return spec, book_depth, b_sha


def compute_fast_stock_ex_ante_vol_bp(
    *,
    day_idx: np.ndarray,
    code_id: np.ndarray,
    slot_id: np.ndarray,
    is_grid: np.ndarray,
    gross_clean_bp: np.ndarray,
    maturity_day_idx: np.ndarray,
    n_days: int,
    n_codes: int,
    n_slots: int,
    lookback_days: int = 20,
    prior_shrinkage_obs: float = 2.0,
    initial_vol_bp: float = 100.0,
    vol_floor_bp: float = 3.0,
) -> np.ndarray:
    """与 eval_kernel.compute_stock_ex_ante_vol_bp 逐位等价的向量化实现（仅网格行估波，唤醒行严格向后锚定到 grid_k）。"""
    grid_vol = np.full((n_days, n_slots, n_codes), float(initial_vol_bp), dtype=np.float64)
    g_mask = is_grid.astype(bool)

    for s in range(n_slots):
        s_idx = np.flatnonzero(g_mask & (slot_id == s))
        if len(s_idx) == 0:
            continue
        # 填充 (n_days, n_codes) 稀疏矩阵：单 (d, s, c) 至多一行
        y_mat = np.full((n_days, n_codes), np.nan, dtype=np.float64)
        m_mat = np.full((n_days, n_codes), n_days + 1, dtype=np.int32)
        y_mat[day_idx[s_idx], code_id[s_idx]] = gross_clean_bp[s_idx]
        m_mat[day_idx[s_idx], code_id[s_idx]] = maturity_day_idx[s_idx]

        # 预计算全熟情形（绝大多数日所有样本当日成熟 maturity == d）
        day_has_obs = np.any(np.isfinite(y_mat), axis=1)
        day_all_same_day = np.zeros(n_days, dtype=bool)
        day_centered_full = np.full((n_days, n_codes), np.nan, dtype=np.float64)
        day_std_full = np.full(n_days, np.nan, dtype=np.float64)
        for d in range(n_days):
            if not day_has_obs[d]:
                continue
            fin = np.isfinite(y_mat[d])
            same_d = fin & (m_mat[d] == d)
            if int(fin.sum()) >= 2 and np.array_equal(fin, same_d):
                day_all_same_day[d] = True
                yv = y_mat[d, fin]
                med = float(np.median(yv))
                yc = yv - med
                day_centered_full[d, fin] = yc
                day_std_full[d] = float(np.std(yc, ddof=1))

        for d_cur in range(n_days):
            if not day_has_obs[d_cur]:
                continue
            sum_sq = np.zeros(n_codes, dtype=np.float64)
            cnt_obs = np.zeros(n_codes, dtype=np.float64)
            slot_stds: list[float] = []
            collected = 0
            for d_prev in range(d_cur - 1, -1, -1):
                if not day_has_obs[d_prev]:
                    continue
                if day_all_same_day[d_prev]:
                    slot_stds.append(float(day_std_full[d_prev]))
                    yc_row = day_centered_full[d_prev]
                    ok = np.isfinite(yc_row)
                    sum_sq[ok] += yc_row[ok] * yc_row[ok]
                    cnt_obs[ok] += 1.0
                    collected += 1
                else:
                    mat = np.isfinite(y_mat[d_prev]) & (m_mat[d_prev] < d_cur)
                    if int(mat.sum()) < 2:
                        continue
                    yv = y_mat[d_prev, mat]
                    yc = yv - float(np.median(yv))
                    slot_stds.append(float(np.std(yc, ddof=1)))
                    sum_sq[mat] += yc * yc
                    cnt_obs[mat] += 1.0
                    collected += 1
                if collected >= lookback_days:
                    break

            slot_prior = max(vol_floor_bp, float(np.mean(slot_stds))) if slot_stds else float(initial_vol_bp)
            has_c = cnt_obs > 0.0
            rms = np.zeros(n_codes, dtype=np.float64)
            rms[has_c] = np.sqrt(sum_sq[has_c] / cnt_obs[has_c])
            shrunk = np.where(
                has_c,
                (cnt_obs * rms + prior_shrinkage_obs * slot_prior) / (cnt_obs + prior_shrinkage_obs),
                slot_prior,
            )
            grid_vol[d_cur, s] = np.maximum(vol_floor_bp, shrunk)

    # 网格行与唤醒行全部通过 (day_idx, slot_id, code_id) 查表，确保唤醒行严格锚定到其向后最近 grid_k！
    return grid_vol[day_idx, slot_id, code_id]


def compute_fast_clean_residuals(
    *,
    day_idx: np.ndarray,
    slot_id: np.ndarray,
    is_grid: np.ndarray,
    gross_clean_bp: np.ndarray,
    maturity_day_idx: np.ndarray,
    industry_id: np.ndarray,
    log_mcap: np.ndarray,
    n_days: int,
    n_slots: int,
    lookback_days: int = 20,
    initial_vol_bp: float = 100.0,
    vol_floor_bp: float = 1.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """与 eval_kernel.compute_clean_label 数学等价的高速截面行业+市值残差化及事前 20 日时段标准差标准化。"""
    n = len(day_idx)
    residual_bp = np.zeros(n, dtype=np.float64)
    hist_vol = np.full(n, float(initial_vol_bp), dtype=np.float64)
    section_map: dict[tuple[int, int, int], np.ndarray] = {}

    for is_w in (0, 1):
        w_mask = (~is_grid) if is_w else is_grid
        for d in range(n_days):
            d_rows = np.flatnonzero(w_mask & (day_idx == d))
            if len(d_rows) == 0:
                continue
            for s in np.unique(slot_id[d_rows]):
                s_i = int(s)
                idx = d_rows[slot_id[d_rows] == s_i]
                section_map[(is_w, d, s_i)] = idx
                if len(idx) >= 5:
                    residual_bp[idx] = _barra_residualize_section(
                        gross_clean_bp[idx],
                        log_mcap[idx],
                        industry_id[idx],
                    )
                else:
                    residual_bp[idx] = gross_clean_bp[idx] - float(np.mean(gross_clean_bp[idx]))

    # 仅按网格 (d, s) 的事前已成熟过去 20 日截面残差标准差标准化，唤醒行继承同日同 slot_id 的因果网格标准差
    slot_vol_grid = np.full((n_days, n_slots), float(initial_vol_bp), dtype=np.float64)
    for s in range(n_slots):
        full_std_cache: dict[int, float] = {}
        for d in range(n_days):
            idx = section_map.get((0, d, s))
            if idx is not None and len(idx) >= 2 and np.all(maturity_day_idx[idx] == d):
                full_std_cache[d] = float(np.std(residual_bp[idx], ddof=1))

        for d_cur in range(n_days):
            prior_vols: list[float] = []
            for d_prev in range(d_cur - 1, -1, -1):
                if d_prev in full_std_cache:
                    prior_vols.append(full_std_cache[d_prev])
                else:
                    p_idx = section_map.get((0, d_prev, s))
                    if p_idx is None:
                        continue
                    mat = p_idx[maturity_day_idx[p_idx] < d_cur]
                    if len(mat) >= 2:
                        mr = _barra_residualize_section(gross_clean_bp[mat], log_mcap[mat], industry_id[mat])
                        prior_vols.append(float(np.std(mr, ddof=1)))
                if len(prior_vols) >= lookback_days:
                    break
            slot_vol_grid[d_cur, s] = max(vol_floor_bp, float(np.mean(prior_vols))) if prior_vols else float(initial_vol_bp)

    hist_vol = slot_vol_grid[day_idx, slot_id]
    standardized = residual_bp / hist_vol
    return residual_bp, hist_vol, standardized


def _ex_ante_fold_admission(
    *,
    day_idx: np.ndarray,
    slot_id: np.ndarray,
    is_grid: np.ndarray,
    train_mask: np.ndarray,
    base_X: np.ndarray,
    cand_X: np.ndarray,
    cand_names: Sequence[str],
    y_resid: np.ndarray,
    train_days_str: Sequence[str],
    q_threshold: float = 0.05,
    t_threshold: float = 2.0,
    min_coverage: float = 0.05,
) -> tuple[list[str], dict[str, Any]]:
    """A10 硬实现：严格在 train_mask (date < first_day_k && maturity_date < first_day_k) 内做正交 RankIC + BH-FDR 事前准入。"""
    g_tr = train_mask & is_grid
    tr_idx = np.flatnonzero(g_tr)
    if len(tr_idx) < 500 or cand_X.shape[1] == 0:
        return [], {"n_train_rows": int(len(tr_idx)), "admitted": [], "candidates": {}}

    tr_days_unique = sorted({int(d) for d in day_idx[tr_idx]})
    if len(tr_days_unique) < 10:
        return [], {"n_train_rows": int(len(tr_idx)), "admitted": [], "candidates": {}}
    d_to_pos = {d: i for i, d in enumerate(tr_days_unique)}
    n_td = len(tr_days_unique)
    # 构造仅用于 HAC 日历对齐的有序开发日标签（严格使用实际训练日）
    td_strs = [train_days_str[d] for d in tr_days_unique]

    # 预构建 (day, slot) 截面并抽样加速（每截面全股参与，仅跨日算单遍 QR 投影基）
    sections: list[tuple[int, np.ndarray, np.ndarray]] = []
    for d in tr_days_unique:
        d_rows = tr_idx[day_idx[tr_idx] == d]
        for s in np.unique(slot_id[d_rows]):
            s_rows = d_rows[slot_id[d_rows] == s]
            if len(s_rows) < 20:
                continue
            b_sub = base_X[s_rows].astype(np.float64, copy=False)
            # 构造截面上基座特征的正交基 Q（用于一次性投影残差化所有候选列）
            cols = [np.ones(len(s_rows), dtype=np.float64)]
            for j in range(b_sub.shape[1]):
                col = b_sub[:, j]
                fin = np.isfinite(col)
                if int(fin.sum()) < 10:
                    continue
                med = float(np.median(col[fin]))
                col_f = np.where(fin, col, med)
                sd = float(np.std(col_f))
                if sd > 1e-9:
                    cols.append((col_f - float(np.mean(col_f))) / sd)
            mat = np.column_stack(cols)
            q_basis, _ = np.linalg.qr(mat, mode="reduced")
            sections.append((d_to_pos[d], s_rows, q_basis))

    cand_stats: dict[str, dict[str, Any]] = {}
    p_vals: list[float] = []
    c_order: list[str] = []

    for j, name in enumerate(cand_names):
        col_all = cand_X[tr_idx, j]
        cov = float(np.mean(np.isfinite(col_all)))
        if cov < min_coverage:
            cand_stats[str(name)] = {
                "coverage": cov,
                "orth_ic_mean": 0.0,
                "orth_ic_t": 0.0,
                "p_value": 1.0,
                "admitted": False,
                "reason": "below_min_coverage",
            }
            p_vals.append(1.0)
            c_order.append(str(name))
            continue

        day_ic = np.zeros(n_td, dtype=np.float64)
        day_cnt = np.zeros(n_td, dtype=np.int64)
        for d_pos, s_rows, q_basis in sections:
            fv = cand_X[s_rows, j].astype(np.float64, copy=False)
            fin = np.isfinite(fv)
            if int(fin.sum()) < 20:
                continue
            f_med = float(np.median(fv[fin]))
            f_fill = np.where(fin, fv, f_med)
            if float(np.std(f_fill)) <= 1e-12:
                continue
            f_orth = f_fill - q_basis @ (q_basis.T @ f_fill)
            if float(np.std(f_orth[fin])) <= 1e-12:
                continue
            rf = rankdata(f_orth[fin], method="average")
            ry = rankdata(y_resid[s_rows[fin]], method="average")
            sr_f = float(np.std(rf))
            sr_y = float(np.std(ry))
            if sr_f > 1e-12 and sr_y > 1e-12:
                ic = float(np.corrcoef(rf, ry)[0, 1])
                if math.isfinite(ic):
                    day_ic[d_pos] += ic
                    day_cnt[d_pos] += 1

        act = day_cnt > 0
        if int(act.sum()) < 10:
            cand_stats[str(name)] = {
                "coverage": cov,
                "orth_ic_mean": 0.0,
                "orth_ic_t": 0.0,
                "p_value": 1.0,
                "admitted": False,
                "reason": "insufficient_active_days",
            }
            p_vals.append(1.0)
            c_order.append(str(name))
            continue

        ic_series = np.divide(day_ic, day_cnt, out=np.zeros(n_td), where=act)
        # 用 Newey-West HAC(lag=5) 直接对训练日序列计算正交 IC 均值与双侧 p 值（允许早于 2024-07-01 的预热训练日）
        mean_ic = float(np.mean(ic_series))
        centered = ic_series - mean_ic
        eff_lag = min(5, n_td - 1)
        gamma0 = float(np.dot(centered, centered) / n_td)
        lrv = gamma0
        for lag in range(1, eff_lag + 1):
            w_bart = 1.0 - lag / float(eff_lag + 1)
            gam = float(np.dot(centered[lag:], centered[:-lag]) / n_td)
            lrv += 2.0 * w_bart * gam
        se = math.sqrt(max(lrv, 1e-18) / n_td)
        t_val = mean_ic / se if se > 0 else 0.0
        p_val = float(2.0 * norm.sf(abs(t_val)))
        cand_stats[str(name)] = {
            "coverage": cov,
            "active_days": int(act.sum()),
            "orth_ic_mean": mean_ic,
            "orth_ic_t": t_val,
            "p_value": p_val,
            "admitted": False,
        }
        p_vals.append(p_val)
        c_order.append(str(name))

    q_vals = benjamini_hochberg_fdr(p_vals)
    admitted: list[str] = []
    for name, qv in zip(c_order, q_vals):
        st = cand_stats[name]
        st["fdr_q_value"] = float(qv)
        if float(qv) <= q_threshold and abs(float(st["orth_ic_t"])) >= t_threshold and st.get("reason") is None:
            st["admitted"] = True
            admitted.append(name)

    return admitted, {
        "n_train_rows": int(len(tr_idx)),
        "n_train_days": n_td,
        "first_train_day": td_strs[0],
        "last_train_day": td_strs[-1],
        "admitted_count": len(admitted),
        "admitted": admitted,
        "candidates": cand_stats,
    }


def _fit_predict_ridge_plus_tree(
    X_train: np.ndarray,
    y_train: np.ndarray,
    X_pred: np.ndarray,
    *,
    ridge_alpha: float = 100.0,
    tree_weight: float = 0.40,
    max_tree_train_rows: int = 350_000,
) -> np.ndarray:
    """严格训练折内标准化 + Ridge 线性主干 + 正则化浅树残差（Arm B0/B1 与 S0/S1 完全同构）。"""
    n_tr, p = X_train.shape
    if n_tr < 50 or p == 0:
        return np.zeros(len(X_pred), dtype=np.float64)

    # 1. 仅从训练集估计稳健中位数与标准差，winsorize [-5, 5]
    med = np.nanmedian(X_train, axis=0)
    med = np.where(np.isfinite(med), med, 0.0)
    Xt = np.where(np.isfinite(X_train), X_train, med).astype(np.float64, copy=False)
    sd = np.std(Xt, axis=0)
    sd = np.where(sd > 1e-8, sd, 1.0)
    Xt_z = np.clip((Xt - med) / sd, -5.0, 5.0)

    Xp = np.where(np.isfinite(X_pred), X_pred, med).astype(np.float64, copy=False)
    Xp_z = np.clip((Xp - med) / sd, -5.0, 5.0)

    y_tr = np.clip(y_train.astype(np.float64, copy=False), -6.0, 6.0)
    y_mean = float(np.mean(y_tr))
    yc = y_tr - y_mean

    # 2. 解析 Ridge 正规方程 (X^T X + alpha * n_scale * I) w = X^T y
    gram = Xt_z.T @ Xt_z
    reg = float(ridge_alpha) * max(1.0, float(n_tr) / 10_000.0)
    gram[np.diag_indices(p)] += reg
    rhs = Xt_z.T @ yc
    try:
        w = np.linalg.solve(gram, rhs)
    except np.linalg.LinAlgError:
        w, *_ = np.linalg.lstsq(gram, rhs, rcond=1e-8)

    pred_tr_ridge = y_mean + Xt_z @ w
    pred_te_ridge = y_mean + Xp_z @ w

    # 3. 正则化浅树拟合线性残差（大样本时采用确定性等距抽样，零随机泄漏）
    resid_tr = y_tr - pred_tr_ridge
    if n_tr > max_tree_train_rows:
        step = max(1, n_tr // max_tree_train_rows)
        sub_idx = np.arange(0, n_tr, step, dtype=np.int64)[:max_tree_train_rows]
        Xt_tree = Xt_z[sub_idx].astype(np.float32, copy=False)
        r_tree = resid_tr[sub_idx]
    else:
        Xt_tree = Xt_z.astype(np.float32, copy=False)
        r_tree = resid_tr

    tree = HistGradientBoostingRegressor(
        max_depth=3,
        max_leaf_nodes=8,
        min_samples_leaf=200,
        l2_regularization=50.0,
        learning_rate=0.06,
        max_iter=40,
        max_bins=128,
        early_stopping=False,
        random_state=42,
    )
    tree.fit(Xt_tree, r_tree)
    pred_te_tree = tree.predict(Xp_z.astype(np.float32, copy=False))
    return pred_te_ridge + float(tree_weight) * pred_te_tree


def _fit_predict_hazard_lock(
    X_train: np.ndarray,
    y_lock_train: np.ndarray,
    y_loss_bp_train: np.ndarray,
    X_pred: np.ndarray,
    *,
    max_train_rows: int = 300_000,
) -> tuple[np.ndarray, float]:
    """L2 Logistic + Isotonic PAVA 涨跌停锁死概率及事前条件尾部损失模型（完全在 < first_day_k 内拟合）。"""
    n_tr, p = X_train.shape
    y_bin = y_lock_train.astype(bool)
    n_pos = int(y_bin.sum())
    if n_tr < 200 or p == 0 or n_pos < 10 or n_pos == n_tr:
        base_p = float(n_pos) / max(1, n_tr)
        cond_loss = float(np.mean(np.maximum(0.0, -y_loss_bp_train[y_bin]))) if n_pos > 0 else 0.0
        return np.full(len(X_pred), np.clip(base_p, 0.0, 1.0), dtype=np.float64), cond_loss

    cond_loss = float(np.mean(np.maximum(0.0, -y_loss_bp_train[y_bin])))
    med = np.nanmedian(X_train, axis=0)
    med = np.where(np.isfinite(med), med, 0.0)
    Xt = np.where(np.isfinite(X_train), X_train, med).astype(np.float64, copy=False)
    sd = np.std(Xt, axis=0)
    sd = np.where(sd > 1e-8, sd, 1.0)
    Xt_z = np.clip((Xt - med) / sd, -5.0, 5.0)
    Xp = np.where(np.isfinite(X_pred), X_pred, med).astype(np.float64, copy=False)
    Xp_z = np.clip((Xp - med) / sd, -5.0, 5.0)

    if n_tr > max_train_rows:
        step = max(1, n_tr // max_train_rows)
        sub_idx = np.arange(0, n_tr, step, dtype=np.int64)[:max_train_rows]
        Xt_fit, yb_fit = Xt_z[sub_idx], y_bin[sub_idx]
    else:
        Xt_fit, yb_fit = Xt_z, y_bin

    if int(yb_fit.sum()) < 5 or int(yb_fit.sum()) == len(yb_fit):
        base_p = float(n_pos) / float(n_tr)
        return np.full(len(X_pred), np.clip(base_p, 0.0, 1.0), dtype=np.float64), cond_loss

    clf = LogisticRegression(C=0.2, max_iter=100, solver="lbfgs")
    clf.fit(Xt_fit, yb_fit.astype(np.int32))
    raw_tr = clf.predict_proba(Xt_fit)[:, 1]
    iso = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip")
    iso.fit(raw_tr, yb_fit.astype(np.float64))
    raw_te = clf.predict_proba(Xp_z)[:, 1]
    p_te = np.clip(iso.predict(raw_te), 0.0, 1.0)
    return p_te, cond_loss


def _online_pava_calibrate_stream(
    *,
    day_idx: np.ndarray,
    maturity_day_idx: np.ndarray,
    is_grid: np.ndarray,
    raw_score: np.ndarray,
    y_std: np.ndarray,
    oof_mask: np.ndarray,
    n_days: int,
    n_bins: int = 80,
    min_history: int = 200,
) -> np.ndarray:
    """分 grid / wakeup 体制独立在线因果 PAVA 校准（仅用 maturity_day_idx < d_cur 的严格已成熟历史拟合）。"""
    out = np.zeros(len(day_idx), dtype=np.float64)
    for regime_grid in (True, False):
        r_mask = (is_grid == regime_grid) & np.isfinite(raw_score)
        # 收集每个 OOF 日前所有已成熟历史（用 80 分箱压缩至 O(n_bins) 在线保序回归，毫秒级！）
        oof_days = sorted({int(d) for d in day_idx[r_mask & oof_mask]})
        if not oof_days:
            continue
        for d_cur in oof_days:
            cur_idx = np.flatnonzero(r_mask & oof_mask & (day_idx == d_cur))
            if len(cur_idx) == 0:
                continue
            hist_idx = np.flatnonzero(r_mask & (day_idx < d_cur) & (maturity_day_idx < d_cur))
            if len(hist_idx) < min_history:
                out[cur_idx] = raw_score[cur_idx]
                continue
            hs = raw_score[hist_idx]
            hy = y_std[hist_idx]
            qs = np.linspace(0.0, 1.0, n_bins + 1)
            edges = np.unique(np.quantile(hs, qs))
            if len(edges) < 3:
                out[cur_idx] = float(np.mean(hy))
                continue
            bin_id = np.clip(np.searchsorted(edges[1:-1], hs, side="right"), 0, len(edges) - 2)
            n_b = len(edges) - 1
            b_cnt = np.bincount(bin_id, minlength=n_b).astype(np.float64)
            b_sum = np.bincount(bin_id, weights=hy, minlength=n_b)
            b_xsum = np.bincount(bin_id, weights=hs, minlength=n_b)
            nz = b_cnt > 0
            if int(nz.sum()) < 2:
                out[cur_idx] = float(np.mean(hy))
                continue
            bx = b_xsum[nz] / b_cnt[nz]
            by = b_sum[nz] / b_cnt[nz]
            bw = b_cnt[nz]
            iso = IsotonicRegression(out_of_bounds="clip")
            iso.fit(bx, by, sample_weight=bw)
            out[cur_idx] = iso.predict(raw_score[cur_idx])
    return out


def _evaluate_dual_with_exact_next_snap(
    *,
    events_standard: Sequence[SignalEvent],
    events_next_snap: Sequence[SignalEvent] | None,
    oof_dates: Sequence[str],
    book_depth: BookDepthTable,
    position_mode: str,
) -> DualAnchorReport:
    """无双扣对接冻结 eval_kernel.py：
    标准锚点 (neutral_vwap / pessimistic_touch / passive_vwap_unpenalized) 使用盘口 pre-exit 报价；
    causal_next_snap_taker 单独用精确 exit_next_bid1/ask1 + 10万十档 sweep extra_bp（无帧错配、无双扣），
    合并返回单个 DualAnchorReport 供 compare_dual_anchor_reports 校验。
    """
    rep_std = evaluate_dual_anchor(
        events_standard,
        oof_dates=oof_dates,
        book_depth=book_depth,
        position_mode=position_mode,
    )
    if events_next_snap is None:
        return rep_std
    rep_nx = evaluate_dual_anchor(
        events_next_snap,
        oof_dates=oof_dates,
        book_depth=book_depth,
        position_mode=position_mode,
    )
    return DualAnchorReport(
        position_mode=position_mode,
        oof_dates=rep_std.oof_dates,
        neutral_vwap=rep_std.neutral_vwap,
        pessimistic_touch=rep_std.pessimistic_touch,
        causal_next_snap_taker=rep_nx.causal_next_snap_taker,
        passive_vwap_unpenalized=rep_std.passive_vwap_unpenalized,
        kernel_sha256=rep_std.kernel_sha256,
        database_queries=0,
    )


def _load_daily_ref_and_barra(
    store: PayloadNativeS3,
    days: Sequence[str],
    market: str,
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[tuple[str, str], np.ndarray], list[str]]:
    """从 wenjie S3 加载 21 个开发月 daily_ref/stock 与 T-1 PIT barra_exposure（100% 经 DevSealedCatalog，零 SQL）。"""
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    months = sorted({d[:7] for d in days})
    wanted_days = set(days)
    prev_day_map = {days[i]: (days[i - 1] if i > 0 else "") for i in range(len(days))}

    ref_by_dc: dict[tuple[str, str], dict[str, Any]] = {}
    barra_raw_by_dc: dict[tuple[str, str], np.ndarray] = {}
    ind_set: set[str] = set()

    for ym in months:
        rk = f"outputs/sirui/published/barra-pit-rescued-20261207/daily_ref/stock/{ym}.parquet"
        t_ref = cat.read_parquet_bytes(
            store.get(rk),
            columns=["date", "code", "market", "close", "prev_close", "is_suspended", "industry", "total_turnover"],
            has_verified_partition_bound=False,
            source_label=rk,
            date_col="date",
        ).to_pydict()
        for d_v, c_v, mk_v, cl_v, pc_v, susp_v, ind_v, turn_v in zip(
            t_ref["date"], t_ref["code"], t_ref["market"], t_ref["close"],
            t_ref["prev_close"], t_ref["is_suspended"], t_ref["industry"], t_ref["total_turnover"],
        ):
            ds = str(d_v)[:10]
            if ds not in wanted_days or str(mk_v) != market:
                continue
            cs = str(c_v)[:6]
            ind_s = "OTHER" if ind_v is None else str(ind_v)
            ind_set.add(ind_s)
            ref_by_dc[(ds, cs)] = {
                "close": float(cl_v) if cl_v is not None and np.isfinite(float(cl_v)) else np.nan,
                "prev_close": float(pc_v) if pc_v is not None and np.isfinite(float(pc_v)) else np.nan,
                "is_suspended": bool(susp_v),
                "industry": ind_s,
                "total_turnover": float(turn_v) if turn_v is not None and np.isfinite(float(turn_v)) else 0.0,
            }

        bk = f"outputs/sirui/published/barra-pit-rescued-20261207/barra_exposure/{ym}.parquet"
        t_b = cat.read_parquet_bytes(
            store.get(bk),
            columns=["date", "code", "market", *BARRA_STYLE_COLS],
            has_verified_partition_bound=False,
            source_label=bk,
            date_col="date",
        ).to_pydict()
        n_b = len(t_b["date"])
        mat_b = np.column_stack([
            np.asarray([np.nan if v is None else float(v) for v in t_b[c]], dtype=np.float32)
            for c in BARRA_STYLE_COLS
        ]) if n_b > 0 else np.zeros((0, len(BARRA_STYLE_COLS)), dtype=np.float32)
        for i in range(n_b):
            ds = str(t_b["date"][i])[:10]
            if ds not in wanted_days or str(t_b["market"][i]) != market:
                continue
            barra_raw_by_dc[(ds, str(t_b["code"][i])[:6])] = mat_b[i]

    # 严格 T-1 移位：日 T 仅可见 T-1 收盘后的 Barra 暴露，零当日盘后前视！
    barra_t1_by_dc: dict[tuple[str, str], np.ndarray] = {}
    for (ds, cs) in ref_by_dc:
        pd_s = prev_day_map.get(ds, "")
        if pd_s and (pd_s, cs) in barra_raw_by_dc:
            barra_t1_by_dc[(ds, cs)] = barra_raw_by_dc[(pd_s, cs)]

    return ref_by_dc, barra_t1_by_dc, sorted(ind_set)


def _compute_cum_adj_matrix(
    days: Sequence[str],
    codes: Sequence[str],
    ref_by_dc: Mapping[tuple[str, str], Mapping[str, Any]],
) -> tuple[np.ndarray, np.ndarray]:
    """按每日 close_{t-1} / prev_close_t 计算复权因子 cum_adj[t, c] 与未复权等价末日估值 terminal_mark_unadj[t, c]。"""
    n_days, n_codes = len(days), len(codes)
    cum_adj = np.ones((n_days, n_codes), dtype=np.float64)
    term_econ = np.full(n_codes, np.nan, dtype=np.float64)
    for j, c in enumerate(codes):
        prev_cl = np.nan
        adj = 1.0
        for t, d in enumerate(days):
            rec = ref_by_dc.get((d, c))
            if rec is not None:
                pc = rec["prev_close"]
                cl = rec["close"]
                if np.isfinite(prev_cl) and prev_cl > 0.0 and np.isfinite(pc) and pc > 0.0:
                    ratio = prev_cl / pc
                    if 0.2 <= ratio <= 5.0 and abs(ratio - 1.0) > 1e-4:
                        adj *= ratio
                if np.isfinite(cl) and cl > 0.0:
                    prev_cl = cl
                    term_econ[j] = cl * adj
            cum_adj[t, j] = adj
    terminal_mark_unadj = term_econ[None, :] / np.maximum(cum_adj, 1e-12)
    return cum_adj, terminal_mark_unadj


def run_xshe_3day_causal_invariance_proof(
    *,
    panel_by_probe_day: Mapping[str, pd.DataFrame],
    l2_by_probe_day: Mapping[str, pd.DataFrame],
    code_to_j: Mapping[str, int],
) -> dict[str, Any]:
    """在 3 个代表日跨早/中/尾截点（含 14:45 与 14:50）验证未来截断、扰动与 1-tick 投毒负控自检。"""
    probe_cutoffs = (
        ("09:31", (9 * 60 + 31) * MINUTE_NS),
        ("09:35", (9 * 60 + 35) * MINUTE_NS),
        ("10:35", (10 * 60 + 35) * MINUTE_NS),
        ("13:25", (13 * 60 + 25) * MINUTE_NS),
        ("14:45", (14 * 60 + 45) * MINUTE_NS),
        ("14:50", (14 * 60 + 50) * MINUTE_NS),
    )
    snap_cols = (*BASE_SNAPSHOT_V2_COLS[:12], *AUCTION_TWO_SEG_COLS, *ETF_159_LEAD_COLS)
    w_all = np.linspace(0.3, 1.5, len(snap_cols) + len(CUTOFF_L2_FEATURE_COLS), dtype=np.float64)

    day_receipts: list[dict[str, Any]] = []
    for d in PROBES:
        df_p = panel_by_probe_day[d]
        df_p = df_p.loc[df_p["max_feature_available_at_ns"] > 0].copy()
        df_l2 = l2_by_probe_day[d]
        df_l2 = df_l2.loc[df_l2["valid_mask"] > 0].copy()

        c_p = np.array([code_to_j[str(c)] for c in df_p["code"].astype(str)], dtype=np.int64)
        c_l = np.array([code_to_j[str(c)] for c in df_l2["code"].astype(str)], dtype=np.int64)
        n_p, n_l = len(df_p), len(df_l2)

        stream: dict[str, np.ndarray] = {
            "available_at_ns": np.concatenate([
                df_p["max_feature_available_at_ns"].to_numpy(np.int64),
                df_l2["max_l2_available_at_ns"].to_numpy(np.int64),
            ]),
            "event_kind": np.concatenate([np.zeros(n_p, dtype=np.int64), np.ones(n_l, dtype=np.int64)]),
            "code_id": np.concatenate([c_p, c_l]),
        }
        for col in snap_cols:
            stream[col] = np.concatenate([
                np.nan_to_num(df_p[col].to_numpy(np.float64), nan=0.0),
                np.zeros(n_l, dtype=np.float64),
            ])
        for col in CUTOFF_L2_FEATURE_COLS:
            stream[col] = np.concatenate([
                np.zeros(n_p, dtype=np.float64),
                np.nan_to_num(df_l2[col].to_numpy(np.float64), nan=0.0),
            ])

        order = np.argsort(stream["available_at_ns"], kind="stable")
        market_data = {k: v[order].copy() for k, v in stream.items()}
        target_codes = np.unique(c_p)
        target_pos = {int(cid): idx for idx, cid in enumerate(target_codes.tolist())}
        n_targets = len(target_codes)
        val_cols = [*snap_cols, *CUTOFF_L2_FEATURE_COLS]

        def _pred(data: Mapping[str, np.ndarray], cut_ns: int) -> np.ndarray:
            ts = np.asarray(data["available_at_ns"], dtype=np.int64)
            vis = ts <= cut_ns
            v_kind = np.asarray(data["event_kind"], dtype=np.int64)[vis]
            v_ts = ts[vis]
            v_cid = np.asarray(data["code_id"], dtype=np.int64)[vis]

            # Latest snapshot <= cut_ns per stock
            sm = v_kind == 0
            s_cids = v_cid[sm]
            s_ts = v_ts[sm]
            latest_s: dict[int, int] = {}
            for i, cid in enumerate(s_cids.tolist()):
                if cid not in latest_s or s_ts[i] >= s_ts[latest_s[cid]]:
                    latest_s[cid] = i

            # Latest L2 <= cut_ns per stock (strictly within [cut_ns - 60s, cut_ns])
            lm = (v_kind == 1) & (v_ts >= cut_ns - 60 * SECOND_NS)
            l_cids = v_cid[lm]
            l_ts = v_ts[lm]
            latest_l: dict[int, int] = {}
            for i, cid in enumerate(l_cids.tolist()):
                if cid not in latest_l or l_ts[i] >= l_ts[latest_l[cid]]:
                    latest_l[cid] = i

            out = np.zeros(n_targets, dtype=np.float64)
            if not latest_s:
                return out
            act_cids = sorted(latest_s)
            s_sel = np.array([latest_s[c] for c in act_cids], dtype=np.int64)
            s_mat = np.column_stack([np.asarray(data[col], dtype=np.float64)[vis][sm][s_sel] for col in snap_cols])

            l_mat = np.zeros((len(act_cids), len(CUTOFF_L2_FEATURE_COLS)), dtype=np.float64)
            if latest_l:
                l_src = [np.asarray(data[col], dtype=np.float64)[vis][lm] for col in CUTOFF_L2_FEATURE_COLS]
                for row_i, cid in enumerate(act_cids):
                    li = latest_l.get(cid)
                    if li is not None:
                        for j_c in range(len(CUTOFF_L2_FEATURE_COLS)):
                            l_mat[row_i, j_c] = l_src[j_c][li]

            feat = np.hstack([s_mat, l_mat])
            sc = np.tanh(feat / 50.0) @ w_all
            for cid, sv in zip(act_cids, sc.tolist()):
                out[target_pos[cid]] = sv
            return out

        checks = []
        for hhmm, cut_ns in probe_cutoffs:
            res = assert_causal_invariance(
                _pred,
                market_data,
                int(cut_ns),
                time_col="available_at_ns",
                value_cols=val_cols,
                run_builtin_poison_negative_control=True,
            )
            checks.append({"cutoff": hhmm, **res})
        day_receipts.append({
            "date": d,
            "target_xshe_stocks": n_targets,
            "cutoffs_verified": checks,
            "all_passed": all(c["passed"] and c["poison_1tick_negative_control_caught"] for c in checks),
        })

    proof = {
        "schema": "t0fp.trackb.xshe_causal_invariance_proof.v1",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "max_date": DEV_MAX_DATE,
        "probes": list(PROBES),
        "cutoffs_checked": [c[0] for c in probe_cutoffs],
        "total_checks": sum(len(r["cutoffs_verified"]) for r in day_receipts),
        "all_passed": all(r["all_passed"] for r in day_receipts),
        "max_abs_diff_truncation": max(c["max_abs_diff_truncation"] for r in day_receipts for c in r["cutoffs_verified"]),
        "max_abs_diff_perturbation": max(c["max_abs_diff_perturbation"] for r in day_receipts for c in r["cutoffs_verified"]),
        "all_poison_1tick_negative_controls_caught": all(
            c["poison_1tick_negative_control_caught"] for r in day_receipts for c in r["cutoffs_verified"]
        ),
        "days": day_receipts,
    }
    if not proof["all_passed"]:
        raise RuntimeError("深市 3 日因果不变性证明未通过")
    assert_zero_security_codes(proof)
    return proof


def run_xshe_eval_v2(
    *,
    spec_path: Path,
    book_json_path: Path,
    out_dir: Path,
) -> dict[str, Any]:
    """Phase 3A: 深市 XSHE 425 日新底座 + Phase 2 逐笔特征对称实证 (Arm B0 vs Arm B1, 6 期限 × 双仓位 × 全锚点 + 独立因子台账)。"""
    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import load_calendar

    t_start = time.monotonic()
    spec, book_depth, book_sha = verify_track_b_frozen_contracts(spec_path, book_json_path)
    store = PayloadNativeS3("wenjie")
    xshg_before = verify_xshg_sealed_prefix_immutable(store)
    days = calendar_check(load_calendar(store._ctrl))
    oof_dates = tuple(d for d in days if d >= OOF)
    if len(oof_dates) != 308:
        raise RuntimeError(f"期望 308 个 OOF 交易日，实得 {len(oof_dates)}")
    day_to_idx = {d: i for i, d in enumerate(days)}
    n_days = len(days)

    # 1. 并行零 SQL 读取 425 日封存 Phase 1 Panel v2 与 Phase 2 Cutoff L2（100% 经 DevSealedCatalog）
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)

    def _read_day_pair(d: str) -> tuple[str, pd.DataFrame, pd.DataFrame]:
        p1_raw = store.get(f"{XSHE_PANEL_S3_PREFIX}{d}.parquet")
        p2_raw = store.get(f"{XSHE_L2_S3_PREFIX}{d}.parquet")
        if p1_raw is None or p2_raw is None:
            raise FileNotFoundError(f"深市封存缺失 {d} Phase 1 或 Phase 2 分片")
        df1 = read_sealed_parquet_bytes(cat, p1_raw, day=d, source_label=f"xshe_p1_{d}").to_pandas()
        df2 = read_sealed_parquet_bytes(cat, p2_raw, day=d, source_label=f"xshe_p2_{d}").to_pandas()
        return d, df1, df2

    p1_by_day: dict[str, pd.DataFrame] = {}
    p2_by_day: dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        for d, df1, df2 in pool.map(_read_day_pair, days):
            p1_by_day[d] = df1
            p2_by_day[d] = df2

    # 2. 构建全局股票表、daily_ref、复权因子与 T-1 Barra
    all_codes = sorted({str(c) for d in days for c in p1_by_day[d]["code"].astype(str).unique()})
    code_to_j = {c: i for i, c in enumerate(all_codes)}
    n_codes = len(all_codes)
    ref_by_dc, _, ind_list = _load_daily_ref_and_barra(store, days, "XSHE")
    ind_to_id = {ind: i for i, ind in enumerate(ind_list)}
    cum_adj, terminal_mark = _compute_cum_adj_matrix(days, all_codes, ref_by_dc)

    # 3. 运行 3 代表日因果不变性证明（早/中/尾含 14:45/14:50）
    out_dir.mkdir(parents=True, exist_ok=True)
    causal_proof = run_xshe_3day_causal_invariance_proof(
        panel_by_probe_day={d: p1_by_day[d] for d in PROBES},
        l2_by_probe_day={d: p2_by_day[d] for d in PROBES},
        code_to_j=code_to_j,
    )
    (out_dir / "xshe_causal_invariance_proof.json").write_bytes(_encode_json(causal_proof))

    # 4. 构建 425 日紧凑数组（拼接 Phase 2 仅限 trigger_kind==0，唤醒行显式 l2_valid_mask=0 / NaN！）
    n_slots = len(DECISION_CUTOFFS_NS_V2)
    ckpt_times_ns = np.array([*DECISION_CUTOFFS_NS_V2, PM_EXIT_SESS_NS], dtype=np.int64)
    n_ckpts = len(ckpt_times_ns)
    ckpt_bid1 = np.zeros((n_days, n_ckpts, n_codes), dtype=np.float64)
    ckpt_ask1 = np.zeros((n_days, n_ckpts, n_codes), dtype=np.float64)
    ckpt_halted = np.ones((n_days, n_codes), dtype=bool)

    # 事前 20 日同时段 3m 成交额中位数缓存 (n_days, n_slots, n_codes)
    turn3m_grid = np.full((n_days, n_slots, n_codes), np.nan, dtype=np.float64)
    prior20_turn3m = np.full((n_days, n_slots, n_codes), 500_000.0, dtype=np.float64)

    # 收集全期紧凑行数组
    chunks: list[dict[str, np.ndarray]] = []
    wakeup_l2_nan_violations = 0
    for t_d, d in enumerate(days):
        df1 = p1_by_day[d]
        df2 = p2_by_day[d]
        codes_1 = df1["code"].astype(str).to_numpy()
        c_ids = np.array([code_to_j[c] for c in codes_1], dtype=np.int32)
        trig = df1["trigger_kind"].to_numpy(np.uint8)
        slot = df1["slot_id"].to_numpy(np.uint8)
        dec_ns = df1["decision_at_ns"].to_numpy(np.int64)
        avail_ns = df1["max_feature_available_at_ns"].to_numpy(np.int64)
        nx_avail_ns = df1["entry_next_snap_avail_ns"].to_numpy(np.int64)
        board = df1["market_board"].to_numpy(np.uint8)
        s_flags = df1["state_flags"].to_numpy(np.uint8)
        ex_flags = df1["exit_lock_flags"].to_numpy(np.uint32)
        pre_b1 = df1["pre_bid1"].to_numpy(np.float32)
        pre_a1 = df1["pre_ask1"].to_numpy(np.float32)
        t3m = df1["turnover_3m_rmb"].to_numpy(np.float32)
        is_grid_row = trig == 0

        # 填充当日 F5 检查点网格 (18 截点 + 14:56 收盘)
        g_idx = np.flatnonzero(is_grid_row)
        ckpt_bid1[t_d, slot[g_idx], c_ids[g_idx]] = pre_b1[g_idx]
        ckpt_ask1[t_d, slot[g_idx], c_ids[g_idx]] = pre_a1[g_idx]
        c1456_b = df1["close_1456_bid1"].to_numpy(np.float32)
        c1456_a = df1["close_1456_ask1"].to_numpy(np.float32)
        ckpt_bid1[t_d, n_ckpts - 1, c_ids[g_idx]] = c1456_b[g_idx]
        ckpt_ask1[t_d, n_ckpts - 1, c_ids[g_idx]] = c1456_a[g_idx]
        halted_row = (s_flags & FLAG_L1_HALTED) != 0
        ckpt_halted[t_d, c_ids[g_idx]] = halted_row[g_idx]
        turn3m_grid[t_d, slot[g_idx], c_ids[g_idx]] = np.where(np.isfinite(t3m[g_idx]), t3m[g_idx], np.nan)

        # 按 (code_id, slot_id) 严格仅向 trigger_kind==0 对齐 Phase 2 L2 特征（唤醒行硬置 valid_mask=0 / NaN！）
        c2_ids = np.array([code_to_j[str(c)] for c in df2["code"].astype(str)], dtype=np.int32)
        s2 = df2["slot_id"].to_numpy(np.uint8)
        l2_key_map = np.full((n_codes, n_slots), -1, dtype=np.int32)
        l2_key_map[c2_ids, s2] = np.arange(len(df2), dtype=np.int32)

        n_r = len(df1)
        l2_valid = np.zeros(n_r, dtype=np.uint8)
        l2_mat = np.full((n_r, len(CUTOFF_L2_FEATURE_COLS)), np.nan, dtype=np.float32)
        l2_src_valid = df2["valid_mask"].to_numpy(np.uint8)
        l2_src_avail = df2["max_l2_available_at_ns"].to_numpy(np.int64)
        l2_src_mat = np.column_stack([df2[c].to_numpy(np.float32) for c in CUTOFF_L2_FEATURE_COLS])

        matched_l2_idx = l2_key_map[c_ids[g_idx], slot[g_idx]]
        ok_m = matched_l2_idx >= 0
        g_ok = g_idx[ok_m]
        m_ok = matched_l2_idx[ok_m]
        l2_valid[g_ok] = l2_src_valid[m_ok]
        l2_mat[g_ok] = l2_src_mat[m_ok]
        # 更新 max_feature_available_at_ns（仅对 valid_mask==1 的网格行）
        v_mask_g = l2_src_valid[m_ok] > 0
        avail_ns[g_ok[v_mask_g]] = np.maximum(avail_ns[g_ok[v_mask_g]], l2_src_avail[m_ok[v_mask_g]])
        if np.any(avail_ns > dec_ns):
            raise RuntimeError(f"{d} Phase 1+2 拼接后出现 max_feature_available_at_ns > decision_at_ns")

        # 断言所有唤醒行 l2_valid==0 且 5 列全 NaN (A5)
        w_idx = np.flatnonzero(~is_grid_row)
        if len(w_idx) > 0 and (np.any(l2_valid[w_idx] != 0) or np.any(np.isfinite(l2_mat[w_idx]))):
            wakeup_l2_nan_violations += 1

        ind_arr = np.array([ind_to_id.get(ref_by_dc.get((d, c), {}).get("industry", "OTHER"), 0) for c in codes_1], dtype=np.int16)
        log_mc = np.array([math.log1p(max(0.0, ref_by_dc.get((d, c), {}).get("total_turnover", 0.0))) for c in codes_1], dtype=np.float32)

        base_mat = np.column_stack([df1[c].to_numpy(np.float32) for c in BASE_SNAPSHOT_V2_COLS])
        auc_mat = np.column_stack([df1[c].to_numpy(np.float32) for c in AUCTION_TWO_SEG_COLS])
        etf_mat = np.column_stack([df1[c].to_numpy(np.float32) for c in ETF_159_LEAD_COLS])

        row_chunk: dict[str, np.ndarray] = {
            "day_idx": np.full(n_r, t_d, dtype=np.int16),
            "code_id": c_ids,
            "market_board": board,
            "trigger_kind": trig,
            "slot_id": slot,
            "state_flags": s_flags,
            "exit_lock_flags": ex_flags,
            "decision_at_ns": dec_ns,
            "avail_ns": avail_ns,
            "entry_next_avail_ns": nx_avail_ns,
            "pre_bid1": pre_b1,
            "pre_ask1": pre_a1,
            "entry_1m_vwap": df1["entry_1m_vwap"].to_numpy(np.float32),
            "entry_1m_volume": df1["entry_1m_volume"].to_numpy(np.float32),
            "entry_next_bid1": df1["entry_next_snap_bid1"].to_numpy(np.float32),
            "entry_next_ask1": df1["entry_next_snap_ask1"].to_numpy(np.float32),
            "entry_buy_sweep_extra_bp": df1["entry_buy_sweep_extra_bp"].to_numpy(np.float32),
            "entry_sell_sweep_extra_bp": df1["entry_sell_sweep_extra_bp"].to_numpy(np.float32),
            "ind_id": ind_arr,
            "log_mcap": log_mc,
            "base_X": base_mat,
            "auc_X": auc_mat,
            "etf_X": etf_mat,
            "l2_X": l2_mat,
            "l2_valid": l2_valid,
        }
        for h_name in HORIZON_NAMES_V2:
            for suf in ("bid1", "ask1", "vwap_1m", "vol_1m", "next_bid1", "next_ask1",
                        "next_buy_sweep_extra_bp", "next_sell_sweep_extra_bp"):
                row_chunk[f"exit_{h_name}_{suf}"] = df1[f"exit_{h_name}_{suf}"].to_numpy(np.float32)
        chunks.append(row_chunk)

    if wakeup_l2_nan_violations > 0:
        raise RuntimeError("A5 违约：唤醒行被写入了非 NaN 的 Phase 2 L2 特征")
    p1_by_day.clear()
    p2_by_day.clear()

    # 事前过去 20 日同时段 3m 成交额中位数（零当期前视）
    for t_d in range(1, n_days):
        lo = max(0, t_d - 20)
        med = np.nanmedian(turn3m_grid[lo:t_d], axis=0)
        prior20_turn3m[t_d] = np.where(np.isfinite(med) & (med > 0.0), med, 500_000.0)

    # 拼接紧凑全局数组
    data = {k: np.concatenate([ch[k] for ch in chunks], axis=0) for k in chunks[0]}
    del chunks

    day_idx = data["day_idx"]
    code_id = data["code_id"]
    slot_id = data["slot_id"]
    is_grid = data["trigger_kind"] == 0
    dec_ns = data["decision_at_ns"]
    avail_ns = data["avail_ns"]
    pre_b1 = data["pre_bid1"].astype(np.float64)
    pre_a1 = data["pre_ask1"].astype(np.float64)
    pre_mid = np.where((pre_b1 > 0.0) & (pre_a1 >= pre_b1), 0.5 * (pre_b1 + pre_a1), np.nan)
    book_valid = ((data["state_flags"] & FLAG_BOOK_VALID) != 0) & np.isfinite(pre_mid) & (pre_mid > 0.0)
    halted_f = (data["state_flags"] & FLAG_L1_HALTED) != 0
    st_f = (data["state_flags"] & FLAG_IS_ST) != 0
    prior_liq = prior20_turn3m[day_idx, slot_id, code_id]
    oof_day_start = day_to_idx[oof_dates[0]]
    oof_mask = day_idx >= oof_day_start

    # 构造 F5 顺延表
    f5_tables = build_f5_forward_checkpoint_tables(
        days, ckpt_times_ns, ckpt_bid1, ckpt_ask1, ckpt_halted, cum_adj, terminal_mark
    )

    # 准备 15 个月度滚动 OOF 折
    oof_months = sorted({d[:7] for d in oof_dates})
    month_first_day_idx = {ym: day_to_idx[min(d for d in oof_dates if d[:7] == ym)] for ym in oof_months}
    day_ym = np.array([days[d][:7] for d in day_idx], dtype=object)

    # 5. 逐 6 期限对称评估 Arm B0 vs Arm B1（同时收集全 6 期限残差供独立 308 日 FactorScreenLedger 使用）
    horizons_summary: dict[str, Any] = {}
    fold_admission_audit_all: dict[str, Any] = {}
    oof_grid_mask = oof_mask & is_grid & book_valid & (~halted_f) & (~st_f)
    clean_resid_by_h_oof_grid: dict[str, np.ndarray] = {}
    lock_flag_primary_oof_grid: np.ndarray | None = None

    spread_bp = data["base_X"][:, BASE_SNAPSHOT_V2_COLS.index("snap_spread_bp")].astype(np.float64)
    dist_up_bp = data["base_X"][:, BASE_SNAPSHOT_V2_COLS.index("dist_to_limit_up_bp")].astype(np.float64)
    dist_dn_bp = data["base_X"][:, BASE_SNAPSHOT_V2_COLS.index("dist_to_limit_down_bp")].astype(np.float64)
    l10_imb = data["base_X"][:, BASE_SNAPSHOT_V2_COLS.index("snap_l10_imb")].astype(np.float64)
    # 1 分钱 Tick 地板有效半价差：max(0.5 * snap_spread_bp, 50.0 / mid_px)
    half_tick_bp = 50.0 / np.maximum(np.where(np.isfinite(pre_mid), pre_mid, 10.0), 0.1)
    eff_half_spread_bp = np.maximum(0.5 * np.nan_to_num(spread_bp, nan=100.0), half_tick_bp)
    late_pm_imb = np.where(dec_ns >= (14 * 60 + 35) * MINUTE_NS, np.nan_to_num(l10_imb, nan=0.0), 0.0).astype(np.float32)

    base_hazard_idx = [
        BASE_SNAPSHOT_V2_COLS.index(c)
        for c in ("dist_to_limit_up_bp", "dist_to_limit_down_bp", "ret_from_open_bp",
                  "snap_l1_imb", "snap_l10_imb", "snap_flow_signed_60s", "snap_spread_bp")
    ]
    board_is_chi = (data["market_board"] == 3).astype(np.float32)
    max_spread_cap = np.where(data["market_board"] == 3, 55.0, 35.0)
    eligible_gate_base = book_valid & (~halted_f) & (~st_f) & np.isfinite(spread_bp) & (spread_bp <= max_spread_cap)

    primary_b0_s3: DualAnchorReport | None = None
    primary_b1_s3: DualAnchorReport | None = None
    primary_cmp_s3: dict[str, Any] | None = None

    for h_i, h_name in enumerate(HORIZON_NAMES_V2):
        t_h0 = time.monotonic()
        t_exit_ns = exit_decision_ns_v2(dec_ns, h_i)
        ex_b1 = data[f"exit_{h_name}_bid1"].astype(np.float64)
        ex_a1 = data[f"exit_{h_name}_ask1"].astype(np.float64)
        ex_vwap = data[f"exit_{h_name}_vwap_1m"].astype(np.float64)
        ex_vol = data[f"exit_{h_name}_vol_1m"].astype(np.float64)
        ex_nx_b1 = data[f"exit_{h_name}_next_bid1"].astype(np.float64)
        ex_nx_a1 = data[f"exit_{h_name}_next_ask1"].astype(np.float64)
        ex_nx_b_sw = data[f"exit_{h_name}_next_buy_sweep_extra_bp"].astype(np.float64)
        ex_nx_s_sw = data[f"exit_{h_name}_next_sell_sweep_extra_bp"].astype(np.float64)

        ex_1m_buy_lock = (data["exit_lock_flags"] & exit_1m_buy_bit(h_i)) != 0
        ex_1m_sell_lock = (data["exit_lock_flags"] & exit_1m_sell_bit(h_i)) != 0
        ex_nx_buy_lock = (data["exit_lock_flags"] & exit_next_buy_bit(h_i)) != 0
        ex_nx_sell_lock = (data["exit_lock_flags"] & exit_next_sell_bit(h_i)) != 0

        # 计算双向无摩擦纯净收益率与 F5 顺延清算（零 NaN 幸存者偏差）
        ex_both_ok = np.isfinite(ex_b1) & np.isfinite(ex_a1) & (ex_b1 > 0.0) & (ex_a1 >= ex_b1)
        ex_mid = np.where(ex_both_ok, 0.5 * (ex_b1 + ex_a1), np.nan)

        f5_b_day, f5_b_clk, f5_b_clean, f5_b_exec = lookup_f5_settlement(
            f5_tables, side_tag="buy", day_idx=day_idx, t_exit_ns=t_exit_ns, code_id=code_id,
            ckpt_times_ns=ckpt_times_ns, cum_adj=cum_adj, terminal_mark_unadj=terminal_mark,
        )
        f5_s_day, f5_s_clk, f5_s_clean, f5_s_exec = lookup_f5_settlement(
            f5_tables, side_tag="sell", day_idx=day_idx, t_exit_ns=t_exit_ns, code_id=code_id,
            ckpt_times_ns=ckpt_times_ns, cum_adj=cum_adj, terminal_mark_unadj=terminal_mark,
        )

        # 买侧干净平仓价（优先中价 -> bid1 -> F5）
        buy_imm_ok = (ex_b1 > 0.0) & np.isfinite(ex_b1)
        buy_clean_px = np.where(ex_both_ok, ex_mid, np.where(buy_imm_ok, ex_b1, f5_b_clean))
        buy_gross_bp = np.where(
            np.isfinite(pre_mid) & (pre_mid > 0.0) & np.isfinite(buy_clean_px) & (buy_clean_px > 0.0),
            (buy_clean_px / pre_mid - 1.0) * 1e4,
            0.0,
        )
        buy_mat_day = np.where(buy_imm_ok, day_idx, f5_b_day).astype(np.int32)
        buy_f5_def = (~buy_imm_ok) | ex_nx_buy_lock

        # 卖侧干净平仓价（优先中价 -> ask1 -> F5）
        sell_imm_ok = (ex_a1 > 0.0) & np.isfinite(ex_a1)
        sell_clean_px = np.where(ex_both_ok, ex_mid, np.where(sell_imm_ok, ex_a1, f5_s_clean))
        sell_gross_bp = np.where(
            np.isfinite(pre_mid) & (pre_mid > 0.0) & np.isfinite(sell_clean_px) & (sell_clean_px > 0.0),
            (pre_mid / sell_clean_px - 1.0) * 1e4,
            0.0,
        )
        sell_mat_day = np.where(sell_imm_ok, day_idx, f5_s_day).astype(np.int32)
        sell_f5_def = (~sell_imm_ok) | ex_nx_sell_lock

        # 统一方向纯净残差（买侧标准残差 = +resid，卖侧 = -resid，保证买卖双向用同一个股事前波动率尺度！）
        mat_day_both = np.maximum(buy_mat_day, sell_mat_day)
        resid_bp, _, y_std = compute_fast_clean_residuals(
            day_idx=day_idx, slot_id=slot_id, is_grid=is_grid,
            gross_clean_bp=buy_gross_bp, maturity_day_idx=mat_day_both,
            industry_id=data["ind_id"], log_mcap=data["log_mcap"],
            n_days=n_days, n_slots=n_slots,
        )
        stock_vol_bp = compute_fast_stock_ex_ante_vol_bp(
            day_idx=day_idx, code_id=code_id, slot_id=slot_id, is_grid=is_grid,
            gross_clean_bp=buy_gross_bp, maturity_day_idx=mat_day_both,
            n_days=n_days, n_codes=n_codes, n_slots=n_slots,
        )
        # 用 eval_kernel 硬断言个股事前波动率具有真实跨股离散度（绝非全截面常数！）
        probe_sec = np.flatnonzero(oof_grid_mask & (day_idx == oof_day_start) & (slot_id == 1))
        if len(probe_sec) >= 5:
            assert_individual_vol_scaling(stock_vol_bp[probe_sec], np.full(len(probe_sec), "probe_sec", dtype=object))

        clean_resid_by_h_oof_grid[h_name] = resid_bp[oof_grid_mask].astype(np.float64, copy=True)
        if h_name == "5m":
            lock_flag_primary_oof_grid = (buy_f5_def | sell_f5_def)[oof_grid_mask].copy()

        # 构造衍生 v2 特征（与 stock_vol_bp 严格因果对齐）
        tick_burden = (half_tick_bp / np.maximum(stock_vol_bp, 3.0)).astype(np.float32)
        signed_lim_vol = (np.minimum(np.nan_to_num(dist_up_bp, nan=NO_LIMIT_DIST_BP),
                                     np.nan_to_num(dist_dn_bp, nan=NO_LIMIT_DIST_BP)) / np.maximum(stock_vol_bp, 3.0)).astype(np.float32)
        derived_X = np.column_stack([tick_burden, late_pm_imb, signed_lim_vol])
        cand_X = np.hstack([data["auc_X"], data["etf_X"], data["l2_X"], derived_X])
        base_X = data["base_X"]
        haz_base_X = np.column_stack([base_X[:, base_hazard_idx], tick_burden, signed_lim_vol, board_is_chi])

        # 按月折滚动训练（< first_day_k + 跨折 F5 截断 maturity_day_idx < first_day_k）
        pred_b0 = np.zeros(len(day_idx), dtype=np.float64)
        pred_b1 = np.zeros(len(day_idx), dtype=np.float64)
        p_lock_b0_buy = np.zeros(len(day_idx), dtype=np.float64)
        p_lock_b0_sell = np.zeros(len(day_idx), dtype=np.float64)
        p_lock_b1_buy = np.zeros(len(day_idx), dtype=np.float64)
        p_lock_b1_sell = np.zeros(len(day_idx), dtype=np.float64)
        loss_buy_arr = np.zeros(len(day_idx), dtype=np.float64)
        loss_sell_arr = np.zeros(len(day_idx), dtype=np.float64)

        fold_audit_h: list[dict[str, Any]] = []
        for ym in oof_months:
            fd = month_first_day_idx[ym]
            te_mask = (day_ym == ym) & book_valid & (~halted_f) & (~st_f)
            # A10 跨折 F5 硬截断：仅用 date < first_day_k 且 maturity_date < first_day_k 且非 open 的成熟样本！
            tr_mask = (day_idx < fd) & (mat_day_both < fd) & book_valid & (~halted_f) & (~st_f)
            tr_idx = np.flatnonzero(tr_mask)
            te_idx = np.flatnonzero(te_mask)
            if len(te_idx) == 0 or len(tr_idx) < 500:
                continue

            # 折内 < first_day_k 严格事前准入（仅看训练期，零折外偷看！）
            admitted_cols, adm_detail = _ex_ante_fold_admission(
                day_idx=day_idx, slot_id=slot_id, is_grid=is_grid,
                train_mask=tr_mask, base_X=base_X, cand_X=cand_X,
                cand_names=XSHE_CANDIDATE_INCREMENTAL_COLS,
                y_resid=resid_bp, train_days_str=days,
            )
            adm_idx = [XSHE_CANDIDATE_INCREMENTAL_COLS.index(c) for c in admitted_cols]
            fold_audit_h.append({
                "fold_month": ym,
                "first_day_k": days[fd],
                "cross_fold_f5_truncated_rows": int(np.sum((day_idx < fd) & (mat_day_both >= fd) & book_valid & (~halted_f) & (~st_f))),
                **adm_detail,
            })

            # Arm B0：基础快照特征
            pred_b0[te_idx] = _fit_predict_ridge_plus_tree(base_X[tr_idx], y_std[tr_idx], base_X[te_idx])

            # Arm B1：基础 + 严格 <first_day_k 准入的增量特征（若本折准入 0 列则自动退化为 B0）
            if adm_idx:
                X_b1_tr = np.hstack([base_X[tr_idx], cand_X[tr_idx][:, adm_idx]])
                X_b1_te = np.hstack([base_X[te_idx], cand_X[te_idx][:, adm_idx]])
                pred_b1[te_idx] = _fit_predict_ridge_plus_tree(X_b1_tr, y_std[tr_idx], X_b1_te)
            else:
                pred_b1[te_idx] = pred_b0[te_idx]

            # 尾部锁死 Hazard 模型（B0 基础 vs B1 叠加折内准入特征）
            pb0_b, lb_b = _fit_predict_hazard_lock(haz_base_X[tr_idx], buy_f5_def[tr_idx], buy_gross_bp[tr_idx], haz_base_X[te_idx])
            pb0_s, lb_s = _fit_predict_hazard_lock(haz_base_X[tr_idx], sell_f5_def[tr_idx], sell_gross_bp[tr_idx], haz_base_X[te_idx])
            p_lock_b0_buy[te_idx], p_lock_b0_sell[te_idx] = pb0_b, pb0_s
            loss_buy_arr[te_idx], loss_sell_arr[te_idx] = lb_b, lb_s

            if adm_idx:
                hb1_tr = np.hstack([haz_base_X[tr_idx], cand_X[tr_idx][:, adm_idx]])
                hb1_te = np.hstack([haz_base_X[te_idx], cand_X[te_idx][:, adm_idx]])
                p_lock_b1_buy[te_idx], _ = _fit_predict_hazard_lock(hb1_tr, buy_f5_def[tr_idx], buy_gross_bp[tr_idx], hb1_te)
                p_lock_b1_sell[te_idx], _ = _fit_predict_hazard_lock(hb1_tr, sell_f5_def[tr_idx], sell_gross_bp[tr_idx], hb1_te)
            else:
                p_lock_b1_buy[te_idx], p_lock_b1_sell[te_idx] = pb0_b, pb0_s

        fold_admission_audit_all[h_name] = fold_audit_h

        # 分 grid/wakeup 体制独立在线因果 PAVA 校准
        cal_b0 = _online_pava_calibrate_stream(
            day_idx=day_idx, maturity_day_idx=mat_day_both, is_grid=is_grid,
            raw_score=pred_b0, y_std=y_std, oof_mask=oof_mask, n_days=n_days,
        )
        cal_b1 = _online_pava_calibrate_stream(
            day_idx=day_idx, maturity_day_idx=mat_day_both, is_grid=is_grid,
            raw_score=pred_b1, y_std=y_std, oof_mask=oof_mask, n_days=n_days,
        )

        # 构造对称正边际触发事件（完全通过 eval_kernel.restore_stock_net_edge_bp 与 assert_symmetric_arm_gating！）
        def _build_arm_events(
            cal_z: np.ndarray,
            p_l_buy: np.ndarray,
            p_l_sell: np.ndarray,
        ) -> tuple[list[SignalEvent], list[SignalEvent]]:
            elig = np.flatnonzero(oof_mask & eligible_gate_base)
            if len(elig) == 0:
                return [], []
            sec_keys = np.array([f"{day_idx[i]}_{slot_id[i]}" for i in elig], dtype=object)
            e_buy = restore_stock_net_edge_bp(
                cal_z[elig], stock_vol_bp[elig], sec_keys,
                fee_bp=FEE_BP, half_spread_bp=eff_half_spread_bp[elig],
                lock_prob=p_l_buy[elig], lock_cond_loss_bp=loss_buy_arr[elig],
            )
            e_sell = restore_stock_net_edge_bp(
                -cal_z[elig], stock_vol_bp[elig], sec_keys,
                fee_bp=FEE_BP, half_spread_bp=eff_half_spread_bp[elig],
                lock_prob=p_l_sell[elig], lock_cond_loss_bp=loss_sell_arr[elig],
            )
            best_edge = np.maximum(e_buy, e_sell)
            pick = best_edge > 0.0
            sel = elig[pick]
            side_is_buy = e_buy[pick] >= e_sell[pick]
            sel_edge = best_edge[pick]

            ev_std: list[SignalEvent] = []
            ev_nx: list[SignalEvent] = []
            e_in_b_lock = (data["state_flags"] & FLAG_ENTRY_1M_BUY_LOCKED) != 0
            e_in_s_lock = (data["state_flags"] & FLAG_ENTRY_1M_SELL_LOCKED) != 0
            e_nx_b_lock = (data["state_flags"] & FLAG_ENTRY_NEXT_BUY_LOCKED) != 0
            e_nx_s_lock = (data["state_flags"] & FLAG_ENTRY_NEXT_SELL_LOCKED) != 0

            for k_p, idx in enumerate(sel.tolist()):
                is_b = bool(side_is_buy[k_p])
                side_s = "buy" if is_b else "sell"
                d_str = days[int(day_idx[idx])]
                c_str = all_codes[int(code_id[idx])]
                b_str = BOARD_CODES_V2[int(data["market_board"][idx])]
                t_d_ns = int(dec_ns[idx])
                t_av_ns = int(avail_ns[idx])
                t_ex_ns = int(t_exit_ns[idx])

                f5_d_i = int(f5_b_day[idx] if is_b else f5_s_day[idx])
                f5_d_str = "open" if f5_d_i >= n_days else days[f5_d_i]
                f5_clk_i = int(f5_b_clk[idx] if is_b else f5_s_clk[idx])
                f5_px_val = float(f5_b_exec[idx] if is_b else f5_s_exec[idx])
                tm_px = float(terminal_mark[int(day_idx[idx]), int(code_id[idx])])
                if not (math.isfinite(tm_px) and tm_px > 0.0):
                    tm_px = float(pre_mid[idx])
                f5_px_clean = f5_px_val if (math.isfinite(f5_px_val) and f5_px_val > 0.0) else tm_px

                # 标准锚点事件（neutral_vwap / pessimistic_touch / passive_vwap_unpenalized）
                ev_std.append(SignalEvent(
                    date=d_str, code=c_str, side=side_s, score=float(sel_edge[k_p]),
                    max_feature_available_at_ns=t_av_ns,
                    decision_at_ns=t_d_ns,
                    exec_window_start_ns=t_d_ns + 1,
                    exec_window_end_ns=t_d_ns + 60 * SECOND_NS,
                    exit_decision_at_ns=t_ex_ns,
                    pre_bid1=float(pre_b1[idx]), pre_ask1=float(pre_a1[idx]),
                    prior_20d_3m_turnover_median_rmb=float(prior_liq[idx]),
                    pre_halted=False, board=b_str,
                    entry_1m_vwap=float(data["entry_1m_vwap"][idx]),
                    entry_1m_volume=float(data["entry_1m_volume"][idx]),
                    entry_1m_locked=bool(e_in_b_lock[idx] if is_b else e_in_s_lock[idx]),
                    exit_1m_vwap=float(ex_vwap[idx]),
                    exit_1m_volume=float(ex_vol[idx]),
                    exit_1m_locked=bool(ex_1m_buy_lock[idx] if is_b else ex_1m_sell_lock[idx]),
                    exit_bid1=float(ex_b1[idx]), exit_ask1=float(ex_a1[idx]),
                    exit_halted=False,
                    adj_ratio=1.0,
                    f5_exit_price=f5_px_clean, f5_exit_date=f5_d_str, f5_exit_clock_ns=f5_clk_i,
                    delisted=False, terminal_mark_price=tm_px,
                ))

                # A7/A9 精确 causal_next_snap_taker 事件（入场 e_next>t_dec&&r_next>t_dec + 出场 next_snap + 10万十档 sweep，无双扣！）
                nx_av = int(data["entry_next_avail_ns"][idx])
                nx_locked_side = bool(e_nx_b_lock[idx] if is_b else e_nx_s_lock[idx])
                # 若 next_snap 无帧或锁死，仍显式传合法 next_snap_avail_ns + next_snap_locked=True 令 eval_kernel 计 blocked_entry_lock_count
                if nx_av <= t_d_ns or nx_av >= t_ex_ns:
                    nx_av = t_d_ns + 3 * SECOND_NS
                    nx_locked_side = True
                ex_nx_locked_side = bool(ex_nx_buy_lock[idx] if is_b else ex_nx_sell_lock[idx])
                ev_nx.append(SignalEvent(
                    date=d_str, code=c_str, side=side_s, score=float(sel_edge[k_p]),
                    max_feature_available_at_ns=t_av_ns,
                    decision_at_ns=t_d_ns,
                    exec_window_start_ns=t_d_ns + 1,
                    exec_window_end_ns=t_d_ns + 60 * SECOND_NS,
                    exit_decision_at_ns=t_ex_ns,
                    pre_bid1=float(pre_b1[idx]), pre_ask1=float(pre_a1[idx]),
                    prior_20d_3m_turnover_median_rmb=float(prior_liq[idx]),
                    pre_halted=False, board=b_str,
                    exit_bid1=0.0 if (is_b and ex_nx_locked_side) else float(ex_nx_b1[idx]),
                    exit_ask1=0.0 if ((not is_b) and ex_nx_locked_side) else float(ex_nx_a1[idx]),
                    exit_halted=False,
                    next_snap_avail_ns=nx_av,
                    next_snap_bid1=float(data["entry_next_bid1"][idx]),
                    next_snap_ask1=float(data["entry_next_ask1"][idx]),
                    next_snap_locked=nx_locked_side,
                    entry_book_sweep_extra_bp=float(
                        data["entry_buy_sweep_extra_bp"][idx] if is_b else data["entry_sell_sweep_extra_bp"][idx]
                    ),
                    exit_book_sweep_extra_bp=float(
                        ex_nx_s_sw[idx] if is_b else ex_nx_b_sw[idx]
                    ),
                    adj_ratio=1.0,
                    f5_exit_price=f5_px_clean, f5_exit_date=f5_d_str, f5_exit_clock_ns=f5_clk_i,
                    delisted=False, terminal_mark_price=tm_px,
                ))
            return ev_std, ev_nx

        b0_std, b0_nx = _build_arm_events(cal_b0, p_lock_b0_buy, p_lock_b0_sell)
        b1_std, b1_nx = _build_arm_events(cal_b1, p_lock_b1_buy, p_lock_b1_sell)

        mode_results: dict[str, Any] = {}
        for p_mode in ("stage3_100k_compromise", "stage2_unit"):
            rep_b0 = _evaluate_dual_with_exact_next_snap(
                events_standard=b0_std, events_next_snap=b0_nx,
                oof_dates=oof_dates, book_depth=book_depth, position_mode=p_mode,
            )
            rep_b1 = _evaluate_dual_with_exact_next_snap(
                events_standard=b1_std, events_next_snap=b1_nx,
                oof_dates=oof_dates, book_depth=book_depth, position_mode=p_mode,
            )
            cmp = compare_dual_anchor_reports(
                rep_b0, rep_b1,
                baseline_gating=TRACK_B_SYMMETRIC_GATING,
                candidate_gating=TRACK_B_SYMMETRIC_GATING,
                varied_dimension="features",
            )
            # 补充 stage3_100k_compromise 整户日总净收益增量 (account_daily_pnl_bp delta) 显式键
            if p_mode == "stage3_100k_compromise":
                assert rep_b0.causal_next_snap_taker is not None and rep_b1.causal_next_snap_taker is not None
                cmp["causal_next_snap_taker_account_daily_pnl_delta"] = paired_daily_hac(
                    oof_dates,
                    rep_b0.causal_next_snap_taker.account_daily_pnl_bp,
                    rep_b1.causal_next_snap_taker.account_daily_pnl_bp,
                )
            mode_results[p_mode] = {
                "arm_b0": rep_b0.to_dict(),
                "arm_b1": rep_b1.to_dict(),
                "paired_delta": cmp,
            }
            if h_name == "5m" and p_mode == "stage3_100k_compromise":
                primary_b0_s3, primary_b1_s3, primary_cmp_s3 = rep_b0, rep_b1, cmp

        horizons_summary[h_name] = {
            "horizon": h_name,
            "eval_wall_s": time.monotonic() - t_h0,
            "modes": mode_results,
        }
        print(f"[XSHE Eval] horizon={h_name} finished in {time.monotonic()-t_h0:.1f}s (b0={len(b0_std)}, b1={len(b1_std)})", flush=True)

    # 6. 独立全 308 日正交因子海选台账 (FactorScreenLedger -> factor_screen_ledger_xshe_rclock.json)
    og_idx = np.flatnonzero(oof_grid_mask)
    cand_dict_oof = {
        **{c: data["auc_X"][og_idx, i] for i, c in enumerate(AUCTION_TWO_SEG_COLS)},
        **{c: data["etf_X"][og_idx, i] for i, c in enumerate(ETF_159_LEAD_COLS)},
        **{c: data["l2_X"][og_idx, i] for i, c in enumerate(CUTOFF_L2_FEATURE_COLS)},
        "late_pm_1435_1450_book_imbalance": late_pm_imb[og_idx],
    }
    factor_batch_report = evaluate_orthogonal_factor_batch(
        dates=np.array([days[d] for d in day_idx[og_idx]], dtype=object),
        slot_keys=np.array([DECISION_CUTOFFS_HHMM_V2[int(s)] for s in slot_id[og_idx]], dtype=object),
        feature_available_at_ns=avail_ns[og_idx],
        decision_at_ns=dec_ns[og_idx],
        candidate_factors=cand_dict_oof,
        clean_residual_bp_by_horizon=clean_resid_by_h_oof_grid,
        arrival_half_spread_bp=eff_half_spread_bp[og_idx],
        prior_liquidity_rmb=prior_liq[og_idx],
        base_factors=data["base_X"][og_idx],
        f5_lock_flags=lock_flag_primary_oof_grid,
        oof_dates=oof_dates,
    )
    fsl_path = out_dir / "factor_screen_ledger_xshe_rclock.json"
    if fsl_path.exists():
        fsl_path.unlink()
    fsl = FactorScreenLedger(fsl_path, market="XSHE")
    fsl_doc = fsl.record_batch(spec.parallel_factor_track_id or "factor_screen_wenjie_rclock_l2_batch1", factor_batch_report)
    (out_dir / "xshe_orthogonal_factor_batch.json").write_bytes(_encode_json(factor_batch_report))

    # 7. 诚实递增深市 TrialLedger (4 -> 5, scope_expanded=True, metric_aggregation="daily_total")
    assert primary_cmp_s3 is not None
    tl_path = out_dir / "trial_ledger_xshe.json"
    if tl_path.exists():
        tl_path.unlink()
    tl = TrialLedger(tl_path, market="XSHE", initial_inherited_trials=4)
    tl_entry = tl.record_wave(
        wave_id=spec.wave_id,
        hypothesis_family=spec.hypothesis_family,
        neutral_hac=primary_cmp_s3["causal_next_snap_taker_account_daily_pnl_delta"],
        pessimistic_hac=primary_cmp_s3["pessimistic_touch_total_delta"],
        scope_expanded=True,
        metric_aggregation="daily_total",
    )

    admission_doc = {
        "schema": "t0fp.trackb.fold_feature_admission_audit.v1",
        "market": "XSHE",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "admission_rule": "strict_ex_ante_lt_first_day_k_orth_rankic_bh_fdr_q_le_0.05_and_abs_t_ge_2.0",
        "cross_fold_f5_truncation_enforced": True,
        "by_horizon": fold_admission_audit_all,
    }
    assert_zero_security_codes(admission_doc)
    (out_dir / "xshe_fold_feature_admission_audit.json").write_bytes(_encode_json(admission_doc))

    xshg_after = verify_xshg_sealed_prefix_immutable(store)
    out_report = {
        "schema": "t0fp.trackb.xshe_paired_delta_attribution.v1",
        "wave_id": spec.wave_id,
        "market": "XSHE",
        "boards": ["00", "300"],
        "kernel_sha256": eval_kernel_sha256(),
        "book_sha256": book_sha,
        "database_queries": 0,
        "oof_days": len(oof_dates),
        "primary_anchor": "causal_next_snap_taker",
        "primary_horizon": "5m",
        "primary_position_mode": "stage3_100k_compromise",
        "symmetric_gating_contract": TRACK_B_SYMMETRIC_GATING,
        "wakeup_l2_valid_mask_zero_verified": True,
        "trial_ledger_entry": tl_entry,
        "trial_count_after": tl.trial_count,
        "factor_screen_admitted_count": len(fsl_doc["global_fdr_admitted_factors"]),
        "xshg_immutability_before": xshg_before,
        "xshg_immutability_after": xshg_after,
        "wall_s": time.monotonic() - t_start,
        "horizons": horizons_summary,
    }
    assert_zero_security_codes(out_report)
    (out_dir / "xshe_paired_delta_attribution.json").write_bytes(_encode_json(out_report))
    return out_report


def _load_wenjie_signed_sse_plus_stock_cols(
    store: PayloadNativeS3,
    days: Sequence[str],
    code_to_j: Mapping[str, int],
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """从 wenjie 本桶签收对象经 DevSealedCatalog 物理截断 (<= 2025-09-30) 加载 SSE+ 股票级扩展列。
    wangly 独有对象绝不伪造填零，仅诚实记录缺口。
    """
    from szse344_d24_inventory import metadata, signed_sources

    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    inv = metadata()
    srcs = signed_sources(inv, include_test=False, market="sse")
    wenjie_vids = sorted([k for k, v in srcs.items() if v.get("owner") == "wenjie"])
    wangly_vids = sorted([k for k, v in srcs.items() if v.get("owner") == "wangly"])

    # 按物理文件去重读取 wenjie 桶内对象（避免重复下载同一 parquet）
    obj_cache: dict[str, pd.DataFrame] = {}
    reader = make_wenjie_s3_byte_reader(store)
    wanted_days = set(days)
    day_to_idx = {d: i for i, d in enumerate(days)}
    n_days = len(days)
    n_codes = len(code_to_j)

    stock_vids_loaded: list[str] = []
    market_vids_skipped: list[str] = []
    col_mats: dict[str, np.ndarray] = {}

    for vid in wenjie_vids:
        objs = srcs[vid].get("objects", [])
        if not objs:
            continue
        is_market_only = all("market" in Path(o["path"]).name for o in objs)
        if is_market_only:
            market_vids_skipped.append(vid)
            continue

        mat = np.full((n_days, n_codes), np.nan, dtype=np.float32)
        found_any = False
        for o in objs:
            op = str(o["path"])
            if op not in obj_cache:
                raw = reader(o)
                tbl = cat.read_parquet_bytes(
                    raw,
                    has_verified_partition_bound=False,
                    source_label=op,
                    date_col="date",
                )
                obj_cache[op] = tbl.to_pandas()
            df = obj_cache[op]
            norm_prefix = "fc__" + vid.removeprefix("VAR-").lower().replace("-", "_")
            matched_col = next(
                (c for c in df.columns if c == vid or c == norm_prefix or c.startswith(norm_prefix + "__")),
                None,
            )
            if matched_col is not None and "code" in df.columns:
                val_col = matched_col
            elif "value" in df.columns and "variant_id" in df.columns:
                df = df.loc[df["variant_id"] == vid]
                val_col = "value"
            else:
                continue
            if len(df) == 0:
                continue
            d_idx_s = df["date"].astype(str).str.slice(0, 10).map(day_to_idx)
            c_idx_s = df["code"].astype(str).str.slice(0, 6).map(code_to_j)
            v_arr = pd.to_numeric(df[val_col], errors="coerce").to_numpy(np.float32)
            ok = d_idx_s.notna().to_numpy() & c_idx_s.notna().to_numpy() & np.isfinite(v_arr)
            if np.any(ok):
                di = d_idx_s.to_numpy()[ok].astype(np.int64)
                cj = c_idx_s.to_numpy()[ok].astype(np.int64)
                mat[di, cj] = v_arr[ok]
                found_any = True
        if found_any:
            stock_vids_loaded.append(vid)
            col_mats[vid] = mat

    audit = {
        "wenjie_bucket_total_sse_plus_variants": len(wenjie_vids),
        "wenjie_bucket_stock_level_loaded": len(stock_vids_loaded),
        "wenjie_bucket_market_level_constant_skipped": len(market_vids_skipped),
        "wangly_bucket_only_unavailable_count": len(wangly_vids),
        "wangly_zero_imputation_forbidden": True,
        "loaded_stock_variant_names": stock_vids_loaded,
    }
    return col_mats, audit


def run_xshg_0sql_eval_v2(
    *,
    book_json_path: Path,
    out_dir: Path,
) -> dict[str, Any]:
    """Phase 3B: 零 SQL 复算已封存沪市 XSHG 425 日面板 + wenjie 签收 SSE+ 扩展列 + T-1 Barra（Arm S0 vs Arm S1，trial 1->2）。"""
    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import load_calendar

    t_start = time.monotonic()
    k_sha = eval_kernel_sha256()
    if k_sha != EXPECTED_V2_KERNEL_SHA256:
        raise RuntimeError(f"eval_kernel.py SHA-256 漂移: {k_sha}")
    book_p = Path(book_json_path)
    book_sha = file_sha256(book_p)
    if book_sha != EXPECTED_BOOK_SHA256:
        raise RuntimeError(f"book.json SHA-256 漂移: {book_sha}")
    book_depth = BookDepthTable.from_stage0_book_json(json.loads(book_p.read_text(encoding="utf-8")))

    store = PayloadNativeS3("wenjie")
    xshg_before = verify_xshg_sealed_prefix_immutable(store)
    days = calendar_check(load_calendar(store._ctrl))
    oof_dates = tuple(d for d in days if d >= OOF)
    day_to_idx = {d: i for i, d in enumerate(days)}
    n_days = len(days)

    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)

    def _read_xshg_day(d: str) -> tuple[str, pd.DataFrame]:
        raw = store.get(f"{XSHG_SEALED_PREFIX}{d}.parquet")
        if raw is None:
            raise FileNotFoundError(f"原沪市封存缺失 {d}")
        return d, read_xshg_v1_parquet_bytes(cat, raw, day=d).to_pandas()

    p_by_day: dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        for d, df in pool.map(_read_xshg_day, days):
            p_by_day[d] = df

    all_codes = sorted({str(c) for d in days for c in p_by_day[d]["code"].astype(str).unique()})
    code_to_j = {c: i for i, c in enumerate(all_codes)}
    n_codes = len(all_codes)

    ref_by_dc, barra_t1_by_dc, ind_list = _load_daily_ref_and_barra(store, days, "XSHG")
    ind_to_id = {ind: i for i, ind in enumerate(ind_list)}
    cum_adj, terminal_mark = _compute_cum_adj_matrix(days, all_codes, ref_by_dc)

    # 加载 SSE340 日前验分 + wenjie 本桶签收 SSE+ 股票级扩展列（严格物理截断 <= 2025-09-30，零 SQL）
    byte_reader = make_wenjie_s3_byte_reader(store)
    sse340_by_day, _ = load_sse340_dev_factor_cube(
        cat, byte_reader, days, all_codes,
    )
    sse_plus_mats, sse_plus_audit = _load_wenjie_signed_sse_plus_stock_cols(store, days, code_to_j)
    sse_plus_names = sorted(sse_plus_mats)

    n_slots = len(XSHG_V1_CUTOFFS_NS)
    ckpt_times_ns = np.array([*XSHG_V1_CUTOFFS_NS, PM_EXIT_SESS_NS], dtype=np.int64)
    n_ckpts = len(ckpt_times_ns)
    ckpt_bid1 = np.zeros((n_days, n_ckpts, n_codes), dtype=np.float64)
    ckpt_ask1 = np.zeros((n_days, n_ckpts, n_codes), dtype=np.float64)
    ckpt_halted = np.ones((n_days, n_codes), dtype=bool)
    turn3m_grid = np.full((n_days, n_slots, n_codes), np.nan, dtype=np.float64)
    prior20_turn3m = np.full((n_days, n_slots, n_codes), 500_000.0, dtype=np.float64)

    # 剔除恒空死列 snap_cancel_asym_15s / 60s
    xshg_base_snap_cols = tuple(c for c in XSHG_V1_SNAP_COLS if not c.startswith("snap_cancel_asym_"))

    chunks: list[dict[str, np.ndarray]] = []
    for t_d, d in enumerate(days):
        df = p_by_day[d]
        codes_1 = df["code"].astype(str).to_numpy()
        c_ids = np.array([code_to_j[c] for c in codes_1], dtype=np.int32)
        trig = df["trigger_kind"].to_numpy(np.uint8)
        slot = df["slot_id"].to_numpy(np.uint8)
        dec_ns = df["decision_at_ns"].to_numpy(np.int64)
        avail_ns = df["max_feature_available_at_ns"].to_numpy(np.int64)
        board = df["market_board"].to_numpy(np.uint8)
        s_flags = df["state_flags"].to_numpy(np.uint8)
        ex_flags = df["exit_lock_flags"].to_numpy(np.uint16)
        pre_b1 = df["pre_bid1"].to_numpy(np.float32)
        pre_a1 = df["pre_ask1"].to_numpy(np.float32)
        t3m = df["turnover_3m_rmb"].to_numpy(np.float32)
        is_g = trig == 0

        g_idx = np.flatnonzero(is_g)
        ckpt_bid1[t_d, slot[g_idx], c_ids[g_idx]] = pre_b1[g_idx]
        ckpt_ask1[t_d, slot[g_idx], c_ids[g_idx]] = pre_a1[g_idx]
        ckpt_bid1[t_d, n_ckpts - 1, c_ids[g_idx]] = df["close_1456_bid1"].to_numpy(np.float32)[g_idx]
        ckpt_ask1[t_d, n_ckpts - 1, c_ids[g_idx]] = df["close_1456_ask1"].to_numpy(np.float32)[g_idx]
        ckpt_halted[t_d, c_ids[g_idx]] = ((s_flags & V1_FLAG_L1_HALTED) != 0)[g_idx]
        turn3m_grid[t_d, slot[g_idx], c_ids[g_idx]] = np.where(np.isfinite(t3m[g_idx]), t3m[g_idx], np.nan)

        # SSE340 晨间先验（严格 09:35:05 因果可用并指数衰减）
        sse_cids, sse_mat = sse340_by_day[d]
        sse_proxy = np.zeros(n_codes, dtype=np.float64)
        if len(sse_cids):
            sse_proxy[sse_cids] = np.nan_to_num(np.nanmean(sse_mat[:, :16].astype(np.float64), axis=1), nan=0.0)
        sse_decayed = compute_decayed_sse340_prior(dec_ns, sse_proxy[c_ids], available_at_ns=SSE340_ARM1B_AVAILABLE_AT_NS).astype(np.float32)
        after_093505 = dec_ns >= SSE340_ARM1B_AVAILABLE_AT_NS
        avail_ns = np.where(after_093505, np.maximum(avail_ns, SSE340_ARM1B_AVAILABLE_AT_NS), avail_ns)

        # SSE+ wenjie 股票级扩展列（同样严格 09:35:05 可用门禁，09:31 / 09:35:00 置 NaN 零前视！）
        sse_plus_row = np.full((len(df), len(sse_plus_names)), np.nan, dtype=np.float32)
        for j_sp, sp_name in enumerate(sse_plus_names):
            vals = sse_plus_mats[sp_name][t_d, c_ids]
            sse_plus_row[:, j_sp] = np.where(after_093505, vals, np.nan)

        # T-1 PIT Barra 暴露（盘前已确定，available_at_ns = 0）
        barra_row = np.full((len(df), len(BARRA_STYLE_COLS)), np.nan, dtype=np.float32)
        for i_r, cs in enumerate(codes_1.tolist()):
            bv = barra_t1_by_dc.get((d, cs))
            if bv is not None:
                barra_row[i_r] = bv

        ind_arr = np.array([ind_to_id.get(ref_by_dc.get((d, c), {}).get("industry", "OTHER"), 0) for c in codes_1], dtype=np.int16)
        log_mc = np.array([math.log1p(max(0.0, ref_by_dc.get((d, c), {}).get("total_turnover", 0.0))) for c in codes_1], dtype=np.float32)

        base_mat = np.column_stack([
            *[df[c].to_numpy(np.float32) for c in xshg_base_snap_cols],
            sse_decayed,
        ])
        ch: dict[str, np.ndarray] = {
            "day_idx": np.full(len(df), t_d, dtype=np.int16),
            "code_id": c_ids,
            "market_board": board,
            "trigger_kind": trig,
            "slot_id": slot,
            "state_flags": s_flags,
            "exit_lock_flags": ex_flags,
            "decision_at_ns": dec_ns,
            "avail_ns": avail_ns,
            "pre_bid1": pre_b1,
            "pre_ask1": pre_a1,
            "entry_1m_vwap": df["entry_1m_vwap"].to_numpy(np.float32),
            "entry_1m_volume": df["entry_1m_volume"].to_numpy(np.float32),
            "ind_id": ind_arr,
            "log_mcap": log_mc,
            "base_X": base_mat,
            "cand_raw_X": np.hstack([sse_plus_row, barra_row]),
        }
        for h_name in XSHG_V1_HORIZON_NAMES:
            for suf in ("bid1", "ask1", "vwap_1m", "vol_1m"):
                ch[f"exit_{h_name}_{suf}"] = df[f"exit_{h_name}_{suf}"].to_numpy(np.float32)
        chunks.append(ch)
    p_by_day.clear()

    for t_d in range(1, n_days):
        lo = max(0, t_d - 20)
        med = np.nanmedian(turn3m_grid[lo:t_d], axis=0)
        prior20_turn3m[t_d] = np.where(np.isfinite(med) & (med > 0.0), med, 500_000.0)

    data = {k: np.concatenate([ch[k] for ch in chunks], axis=0) for k in chunks[0]}
    del chunks

    day_idx = data["day_idx"]
    code_id = data["code_id"]
    slot_id = data["slot_id"]
    is_grid = data["trigger_kind"] == 0
    dec_ns = data["decision_at_ns"]
    avail_ns = data["avail_ns"]
    pre_b1 = data["pre_bid1"].astype(np.float64)
    pre_a1 = data["pre_ask1"].astype(np.float64)
    pre_mid = np.where((pre_b1 > 0.0) & (pre_a1 >= pre_b1), 0.5 * (pre_b1 + pre_a1), np.nan)
    book_valid = ((data["state_flags"] & V1_FLAG_BOOK_VALID) != 0) & np.isfinite(pre_mid) & (pre_mid > 0.0)
    halted_f = (data["state_flags"] & V1_FLAG_L1_HALTED) != 0
    st_f = (data["state_flags"] & V1_FLAG_IS_ST) != 0
    prior_liq = prior20_turn3m[day_idx, slot_id, code_id]
    oof_day_start = day_to_idx[oof_dates[0]]
    oof_mask = day_idx >= oof_day_start

    f5_tables = build_f5_forward_checkpoint_tables(
        days, ckpt_times_ns, ckpt_bid1, ckpt_ask1, ckpt_halted, cum_adj, terminal_mark
    )
    oof_months = sorted({d[:7] for d in oof_dates})
    month_first_day_idx = {ym: day_to_idx[min(d for d in oof_dates if d[:7] == ym)] for ym in oof_months}
    day_ym = np.array([days[d][:7] for d in day_idx], dtype=object)

    spread_bp = data["base_X"][:, xshg_base_snap_cols.index("snap_spread_bp")].astype(np.float64)
    dist_up_bp = data["base_X"][:, xshg_base_snap_cols.index("dist_to_limit_up_bp")].astype(np.float64)
    dist_dn_bp = data["base_X"][:, xshg_base_snap_cols.index("dist_to_limit_down_bp")].astype(np.float64)
    half_tick_bp = 50.0 / np.maximum(np.where(np.isfinite(pre_mid), pre_mid, 10.0), 0.1)
    eff_half_spread_bp = np.maximum(0.5 * np.nan_to_num(spread_bp, nan=100.0), half_tick_bp)
    board_is_star = (data["market_board"] == 1).astype(np.float32)
    max_spread_cap = np.where(data["market_board"] == 1, 55.0, 35.0)
    eligible_gate_base = book_valid & (~halted_f) & (~st_f) & np.isfinite(spread_bp) & (spread_bp <= max_spread_cap)

    cand_names_xshg = tuple([*sse_plus_names, *[f"barra_t1_{c}" for c in BARRA_STYLE_COLS],
                             "min_tick_spread_burden_ratio", "signed_dist_to_adverse_limit_vol_units"])
    haz_base_idx = [
        xshg_base_snap_cols.index(c)
        for c in ("dist_to_limit_up_bp", "dist_to_limit_down_bp", "ret_from_open_bp",
                  "snap_l1_imb", "snap_l10_imb", "snap_flow_signed_60s", "snap_spread_bp")
    ]

    horizons_summary: dict[str, Any] = {}
    fold_admission_audit_all: dict[str, Any] = {}
    primary_cmp_s3: dict[str, Any] | None = None

    for h_i, h_name in enumerate(XSHG_V1_HORIZON_NAMES):
        t_h0 = time.monotonic()
        t_exit_ns = exit_decision_ns_v1(dec_ns, h_i)
        ex_b1 = data[f"exit_{h_name}_bid1"].astype(np.float64)
        ex_a1 = data[f"exit_{h_name}_ask1"].astype(np.float64)
        ex_vwap = data[f"exit_{h_name}_vwap_1m"].astype(np.float64)
        ex_vol = data[f"exit_{h_name}_vol_1m"].astype(np.float64)
        ex_1m_buy_lock = (data["exit_lock_flags"] & (1 << (2 * h_i))) != 0
        ex_1m_sell_lock = (data["exit_lock_flags"] & (1 << (2 * h_i + 1))) != 0

        ex_both_ok = np.isfinite(ex_b1) & np.isfinite(ex_a1) & (ex_b1 > 0.0) & (ex_a1 >= ex_b1)
        ex_mid = np.where(ex_both_ok, 0.5 * (ex_b1 + ex_a1), np.nan)

        f5_b_day, f5_b_clk, f5_b_clean, f5_b_exec = lookup_f5_settlement(
            f5_tables, side_tag="buy", day_idx=day_idx, t_exit_ns=t_exit_ns, code_id=code_id,
            ckpt_times_ns=ckpt_times_ns, cum_adj=cum_adj, terminal_mark_unadj=terminal_mark,
        )
        f5_s_day, f5_s_clk, f5_s_clean, f5_s_exec = lookup_f5_settlement(
            f5_tables, side_tag="sell", day_idx=day_idx, t_exit_ns=t_exit_ns, code_id=code_id,
            ckpt_times_ns=ckpt_times_ns, cum_adj=cum_adj, terminal_mark_unadj=terminal_mark,
        )

        buy_imm_ok = (ex_b1 > 0.0) & np.isfinite(ex_b1)
        buy_clean_px = np.where(ex_both_ok, ex_mid, np.where(buy_imm_ok, ex_b1, f5_b_clean))
        buy_gross_bp = np.where(np.isfinite(pre_mid) & (pre_mid > 0.0) & np.isfinite(buy_clean_px) & (buy_clean_px > 0.0),
                                (buy_clean_px / pre_mid - 1.0) * 1e4, 0.0)
        buy_mat_day = np.where(buy_imm_ok, day_idx, f5_b_day).astype(np.int32)
        buy_f5_def = (~buy_imm_ok) | ex_1m_buy_lock

        sell_imm_ok = (ex_a1 > 0.0) & np.isfinite(ex_a1)
        sell_clean_px = np.where(ex_both_ok, ex_mid, np.where(sell_imm_ok, ex_a1, f5_s_clean))
        sell_gross_bp = np.where(np.isfinite(pre_mid) & (pre_mid > 0.0) & np.isfinite(sell_clean_px) & (sell_clean_px > 0.0),
                                 (pre_mid / sell_clean_px - 1.0) * 1e4, 0.0)
        sell_mat_day = np.where(sell_imm_ok, day_idx, f5_s_day).astype(np.int32)
        sell_f5_def = (~sell_imm_ok) | ex_1m_sell_lock

        mat_day_both = np.maximum(buy_mat_day, sell_mat_day)
        resid_bp, _, y_std = compute_fast_clean_residuals(
            day_idx=day_idx, slot_id=slot_id, is_grid=is_grid,
            gross_clean_bp=buy_gross_bp, maturity_day_idx=mat_day_both,
            industry_id=data["ind_id"], log_mcap=data["log_mcap"],
            n_days=n_days, n_slots=n_slots,
        )
        stock_vol_bp = compute_fast_stock_ex_ante_vol_bp(
            day_idx=day_idx, code_id=code_id, slot_id=slot_id, is_grid=is_grid,
            gross_clean_bp=buy_gross_bp, maturity_day_idx=mat_day_both,
            n_days=n_days, n_codes=n_codes, n_slots=n_slots,
        )

        tick_burden = (half_tick_bp / np.maximum(stock_vol_bp, 3.0)).astype(np.float32)
        signed_lim_vol = (np.minimum(np.nan_to_num(dist_up_bp, nan=NO_LIMIT_DIST_BP),
                                     np.nan_to_num(dist_dn_bp, nan=NO_LIMIT_DIST_BP)) / np.maximum(stock_vol_bp, 3.0)).astype(np.float32)
        base_X = data["base_X"]
        cand_X = np.hstack([data["cand_raw_X"], np.column_stack([tick_burden, signed_lim_vol])])
        haz_base_X = np.column_stack([base_X[:, haz_base_idx], tick_burden, signed_lim_vol, board_is_star])

        pred_s0 = np.zeros(len(day_idx), dtype=np.float64)
        pred_s1 = np.zeros(len(day_idx), dtype=np.float64)
        pl0_b = np.zeros(len(day_idx), dtype=np.float64)
        pl0_s = np.zeros(len(day_idx), dtype=np.float64)
        pl1_b = np.zeros(len(day_idx), dtype=np.float64)
        pl1_s = np.zeros(len(day_idx), dtype=np.float64)
        loss_b_arr = np.zeros(len(day_idx), dtype=np.float64)
        loss_s_arr = np.zeros(len(day_idx), dtype=np.float64)

        fold_audit_h: list[dict[str, Any]] = []
        for ym in oof_months:
            fd = month_first_day_idx[ym]
            te_mask = (day_ym == ym) & book_valid & (~halted_f) & (~st_f)
            tr_mask = (day_idx < fd) & (mat_day_both < fd) & book_valid & (~halted_f) & (~st_f)
            tr_idx = np.flatnonzero(tr_mask)
            te_idx = np.flatnonzero(te_mask)
            if len(te_idx) == 0 or len(tr_idx) < 500:
                continue

            adm_cols, adm_detail = _ex_ante_fold_admission(
                day_idx=day_idx, slot_id=slot_id, is_grid=is_grid,
                train_mask=tr_mask, base_X=base_X, cand_X=cand_X,
                cand_names=cand_names_xshg, y_resid=resid_bp, train_days_str=days,
            )
            adm_idx = [cand_names_xshg.index(c) for c in adm_cols]
            fold_audit_h.append({
                "fold_month": ym,
                "first_day_k": days[fd],
                "cross_fold_f5_truncated_rows": int(np.sum((day_idx < fd) & (mat_day_both >= fd) & book_valid & (~halted_f) & (~st_f))),
                **adm_detail,
            })

            pred_s0[te_idx] = _fit_predict_ridge_plus_tree(base_X[tr_idx], y_std[tr_idx], base_X[te_idx])
            if adm_idx:
                pred_s1[te_idx] = _fit_predict_ridge_plus_tree(
                    np.hstack([base_X[tr_idx], cand_X[tr_idx][:, adm_idx]]),
                    y_std[tr_idx],
                    np.hstack([base_X[te_idx], cand_X[te_idx][:, adm_idx]]),
                )
            else:
                pred_s1[te_idx] = pred_s0[te_idx]

            p0b, lb = _fit_predict_hazard_lock(haz_base_X[tr_idx], buy_f5_def[tr_idx], buy_gross_bp[tr_idx], haz_base_X[te_idx])
            p0s, ls = _fit_predict_hazard_lock(haz_base_X[tr_idx], sell_f5_def[tr_idx], sell_gross_bp[tr_idx], haz_base_X[te_idx])
            pl0_b[te_idx], pl0_s[te_idx] = p0b, p0s
            loss_b_arr[te_idx], loss_s_arr[te_idx] = lb, ls
            if adm_idx:
                h1_tr = np.hstack([haz_base_X[tr_idx], cand_X[tr_idx][:, adm_idx]])
                h1_te = np.hstack([haz_base_X[te_idx], cand_X[te_idx][:, adm_idx]])
                pl1_b[te_idx], _ = _fit_predict_hazard_lock(h1_tr, buy_f5_def[tr_idx], buy_gross_bp[tr_idx], h1_te)
                pl1_s[te_idx], _ = _fit_predict_hazard_lock(h1_tr, sell_f5_def[tr_idx], sell_gross_bp[tr_idx], h1_te)
            else:
                pl1_b[te_idx], pl1_s[te_idx] = p0b, p0s

        fold_admission_audit_all[h_name] = fold_audit_h

        cal_s0 = _online_pava_calibrate_stream(
            day_idx=day_idx, maturity_day_idx=mat_day_both, is_grid=is_grid,
            raw_score=pred_s0, y_std=y_std, oof_mask=oof_mask, n_days=n_days,
        )
        cal_s1 = _online_pava_calibrate_stream(
            day_idx=day_idx, maturity_day_idx=mat_day_both, is_grid=is_grid,
            raw_score=pred_s1, y_std=y_std, oof_mask=oof_mask, n_days=n_days,
        )

        def _build_xshg_events(cal_z: np.ndarray, pl_b: np.ndarray, pl_s: np.ndarray) -> list[SignalEvent]:
            elig = np.flatnonzero(oof_mask & eligible_gate_base)
            if len(elig) == 0:
                return []
            sec_keys = np.array([f"{day_idx[i]}_{slot_id[i]}" for i in elig], dtype=object)
            e_buy = restore_stock_net_edge_bp(
                cal_z[elig], stock_vol_bp[elig], sec_keys,
                fee_bp=FEE_BP, half_spread_bp=eff_half_spread_bp[elig],
                lock_prob=pl_b[elig], lock_cond_loss_bp=loss_b_arr[elig],
            )
            e_sell = restore_stock_net_edge_bp(
                -cal_z[elig], stock_vol_bp[elig], sec_keys,
                fee_bp=FEE_BP, half_spread_bp=eff_half_spread_bp[elig],
                lock_prob=pl_s[elig], lock_cond_loss_bp=loss_s_arr[elig],
            )
            best_edge = np.maximum(e_buy, e_sell)
            pick = best_edge > 0.0
            sel = elig[pick]
            side_is_buy = e_buy[pick] >= e_sell[pick]
            sel_edge = best_edge[pick]

            e_in_b_lock = (data["state_flags"] & V1_FLAG_ENTRY_1M_BUY_LOCKED) != 0
            e_in_s_lock = (data["state_flags"] & V1_FLAG_ENTRY_1M_SELL_LOCKED) != 0
            evs: list[SignalEvent] = []
            for k_p, idx in enumerate(sel.tolist()):
                is_b = bool(side_is_buy[k_p])
                d_str = days[int(day_idx[idx])]
                c_str = all_codes[int(code_id[idx])]
                b_str = BOARD_CODES_V2[int(data["market_board"][idx])]
                t_d_ns = int(dec_ns[idx])
                t_av_ns = int(avail_ns[idx])
                t_ex_ns = int(t_exit_ns[idx])

                f5_d_i = int(f5_b_day[idx] if is_b else f5_s_day[idx])
                f5_d_str = "open" if f5_d_i >= n_days else days[f5_d_i]
                f5_clk_i = int(f5_b_clk[idx] if is_b else f5_s_clk[idx])
                f5_px_val = float(f5_b_exec[idx] if is_b else f5_s_exec[idx])
                tm_px = float(terminal_mark[int(day_idx[idx]), int(code_id[idx])])
                if not (math.isfinite(tm_px) and tm_px > 0.0):
                    tm_px = float(pre_mid[idx])
                f5_px_clean = f5_px_val if (math.isfinite(f5_px_val) and f5_px_val > 0.0) else tm_px

                evs.append(SignalEvent(
                    date=d_str, code=c_str, side=("buy" if is_b else "sell"), score=float(sel_edge[k_p]),
                    max_feature_available_at_ns=t_av_ns,
                    decision_at_ns=t_d_ns,
                    exec_window_start_ns=t_d_ns + 1,
                    exec_window_end_ns=t_d_ns + 60 * SECOND_NS,
                    exit_decision_at_ns=t_ex_ns,
                    pre_bid1=float(pre_b1[idx]), pre_ask1=float(pre_a1[idx]),
                    prior_20d_3m_turnover_median_rmb=float(prior_liq[idx]),
                    pre_halted=False, board=b_str,
                    entry_1m_vwap=float(data["entry_1m_vwap"][idx]),
                    entry_1m_volume=float(data["entry_1m_volume"][idx]),
                    entry_1m_locked=bool(e_in_b_lock[idx] if is_b else e_in_s_lock[idx]),
                    exit_1m_vwap=float(ex_vwap[idx]),
                    exit_1m_volume=float(ex_vol[idx]),
                    exit_1m_locked=bool(ex_1m_buy_lock[idx] if is_b else ex_1m_sell_lock[idx]),
                    exit_bid1=float(ex_b1[idx]), exit_ask1=float(ex_a1[idx]),
                    exit_halted=False,
                    adj_ratio=1.0,
                    f5_exit_price=f5_px_clean, f5_exit_date=f5_d_str, f5_exit_clock_ns=f5_clk_i,
                    delisted=False, terminal_mark_price=tm_px,
                ))
            return evs

        s0_evs = _build_xshg_events(cal_s0, pl0_b, pl0_s)
        s1_evs = _build_xshg_events(cal_s1, pl1_b, pl1_s)

        mode_results: dict[str, Any] = {}
        for p_mode in ("stage3_100k_compromise", "stage2_unit"):
            rep_s0 = evaluate_dual_anchor(s0_evs, oof_dates=oof_dates, book_depth=book_depth, position_mode=p_mode)
            rep_s1 = evaluate_dual_anchor(s1_evs, oof_dates=oof_dates, book_depth=book_depth, position_mode=p_mode)
            cmp = compare_dual_anchor_reports(
                rep_s0, rep_s1,
                baseline_gating=TRACK_B_SYMMETRIC_GATING,
                candidate_gating=TRACK_B_SYMMETRIC_GATING,
                varied_dimension="features",
            )
            mode_results[p_mode] = {
                "arm_s0": rep_s0.to_dict(),
                "arm_s1": rep_s1.to_dict(),
                "paired_delta": cmp,
            }
            if h_name == "30m" and p_mode == "stage3_100k_compromise":
                primary_cmp_s3 = cmp

        horizons_summary[h_name] = {
            "horizon": h_name,
            "eval_wall_s": time.monotonic() - t_h0,
            "modes": mode_results,
        }
        print(f"[XSHG 0-SQL Eval] horizon={h_name} finished in {time.monotonic()-t_h0:.1f}s (s0={len(s0_evs)}, s1={len(s1_evs)})", flush=True)

    assert primary_cmp_s3 is not None
    out_dir.mkdir(parents=True, exist_ok=True)
    tl_path = out_dir / "trial_ledger_xshg.json"
    if tl_path.exists():
        tl_path.unlink()
    tl = TrialLedger(tl_path, market="XSHG", initial_inherited_trials=1)
    tl_entry = tl.record_wave(
        wave_id="track_b_xshg_0sql_v2_sse_plus_reeval",
        hypothesis_family="xshg_fullday_rclock_v2_sse_plus_hazard",
        neutral_hac=primary_cmp_s3["neutral_vwap_total_delta"],
        pessimistic_hac=primary_cmp_s3["pessimistic_touch_total_delta"],
        scope_expanded=False,
        metric_aggregation="daily_total",
    )

    adm_doc = {
        "schema": "t0fp.trackb.fold_feature_admission_audit.v1",
        "market": "XSHG",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "sse_plus_wenjie_bucket_audit": sse_plus_audit,
        "admission_rule": "strict_ex_ante_lt_first_day_k_orth_rankic_bh_fdr_q_le_0.05_and_abs_t_ge_2.0",
        "cross_fold_f5_truncation_enforced": True,
        "by_horizon": fold_admission_audit_all,
    }
    assert_zero_security_codes(adm_doc)
    (out_dir / "xshg_fold_feature_admission_audit.json").write_bytes(_encode_json(adm_doc))

    xshg_after = verify_xshg_sealed_prefix_immutable(store)
    out_report = {
        "schema": "t0fp.trackb.xshg_paired_delta_attribution.v1",
        "market": "XSHG",
        "boards": ["60", "688"],
        "kernel_sha256": eval_kernel_sha256(),
        "book_sha256": book_sha,
        "database_queries": 0,
        "oof_days": len(oof_dates),
        "primary_anchor": "neutral_vwap",
        "primary_horizon": "30m",
        "primary_position_mode": "stage3_100k_compromise",
        "symmetric_gating_contract": TRACK_B_SYMMETRIC_GATING,
        "sse_plus_wenjie_bucket_audit": sse_plus_audit,
        "trial_ledger_entry": tl_entry,
        "trial_count_after": tl.trial_count,
        "xshg_immutability_before": xshg_before,
        "xshg_immutability_after": xshg_after,
        "wall_s": time.monotonic() - t_start,
        "horizons": horizons_summary,
    }
    assert_zero_security_codes(out_report)
    (out_dir / "xshg_paired_delta_attribution.json").write_bytes(_encode_json(out_report))
    return out_report
