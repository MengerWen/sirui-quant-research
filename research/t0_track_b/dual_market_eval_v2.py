"""轨道 B（wenjie 双市）按月折 <first_day_k 事前准入、v2 个股波动率+1分钱Tick地板+Hazard+Ridge/浅树对称实证引擎。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import gc
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import pickle
import selectors
import sys
import threading
import time
from typing import Any, Callable, Mapping, Sequence
import warnings

try:
    import resource as _resource
except ImportError:  # Windows
    _resource = None  # type: ignore[assignment]

import numpy as np
import pandas as pd
import pyarrow as pa
from scipy.stats import norm, rankdata
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression

from research.t0_eval_fixture import dev_catalog, wave_spec_schema
from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    CatalogBoundaryError,
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
    materialize_truncated_parquet_slice,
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
    OrthogonalFactorEval,
    _binary_auc_1d,
    benjamini_hochberg_fdr,
    classify_signal_half_life,
    evaluate_orthogonal_factor_batch,
)
from research.t0_eval_fixture.eval_kernel import (
    CausalLeakageError,
    _as_int64_timestamps,
    summarize_daily_series,
)
from research.t0_eval_fixture.execution import dev as _dev_date_guard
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
    "calibration": "separate_grid_wakeup_causal_monthly_fold_pava",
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


class _ThreadLocalWenjieS3:
    """线程局部 PayloadNativeS3 池：为每个工作线程维护独立本机 127.0.0.1:9000 S3 连接，避免单锁串行化。"""

    def __init__(self, bucket: str = "wenjie") -> None:
        self._bucket = bucket
        self._local = threading.local()

    def _conn(self) -> PayloadNativeS3:
        c = getattr(self._local, "s3", None)
        if c is None:
            c = PayloadNativeS3(self._bucket)
            self._local.s3 = c
        return c

    def get(self, key: str) -> bytes | None:
        return self._conn().get(key)

    def make_byte_reader(self) -> Callable[[dict[str, Any]], bytes]:
        def _reader(rec: dict[str, Any]) -> bytes:
            p = Path(rec["path"])
            try:
                key = p.relative_to(WENJIE_MOUNT).as_posix()
            except ValueError:
                key = str(rec["path"]).lstrip("/")
            raw = self.get(key)
            if raw is None:
                raise FileNotFoundError(f"wenjie S3 未找到对象: {key}")
            exp_bytes = rec.get("bytes")
            if exp_bytes is not None and len(raw) != int(exp_bytes):
                raise ValueError(f"S3 对象长度不符 ({len(raw)} != {exp_bytes}): {key}")
            exp_sha = rec.get("sha256")
            if exp_sha is not None and sha256(raw).hexdigest() != exp_sha:
                raise ValueError(f"S3 对象 SHA-256 不符: {key}")
            return raw

        return _reader


def _peak_rss_gib() -> float:
    """读取进程峰值物理内存 (GiB)；Linux ru_maxrss 单位为 KiB，Windows 返回 0.0。"""
    if _resource is None or os.name != "posix":
        return 0.0
    return float(_resource.getrusage(_resource.RUSAGE_SELF).ru_maxrss) / (1024.0 * 1024.0)


def _barra_residualize_section_fast(
    y_bp: np.ndarray,
    log_mcap: np.ndarray | None,
    industry_id: np.ndarray | None,
) -> np.ndarray:
    """基于 Frisch-Waugh-Lovell 定理的 O(N) 行业+市值截面残差化，与冻结 _barra_residualize_section 逐位等价 (atol <= 1e-12)。"""
    n = len(y_bp)
    if n == 0:
        return y_bp.copy()
    y = np.asarray(y_bp, dtype=np.float64)
    if industry_id is None and log_mcap is None:
        return y - float(np.mean(y))

    has_s = False
    s_norm: np.ndarray | None = None
    if log_mcap is not None:
        s = np.asarray(log_mcap, dtype=np.float64)
        fin_s = np.isfinite(s)
        med = float(np.median(s[fin_s])) if fin_s.any() else 0.0
        if not fin_s.all():
            s = np.where(fin_s, s, med)
        s_std = float(np.std(s))
        if s_std > 1e-9:
            has_s = True
            s_norm = (s - float(np.mean(s))) / s_std

    n_base_cols = 2 if has_s else 1
    use_ind = False
    g_ids: np.ndarray | None = None
    n_groups = 0

    if industry_id is not None:
        ind_arr = np.asarray(industry_id)
        if np.issubdtype(ind_arr.dtype, np.integer) and int(ind_arr.min()) >= 0 and int(ind_arr.max()) < 4096:
            max_id = int(ind_arr.max())
            counts = np.bincount(ind_arr, minlength=max_id + 1)
            valid_ks = np.flatnonzero(counts >= 3)
            if len(valid_ks) > 1 and n > n_base_cols + len(valid_ks) + 2:
                use_ind = True
                # 将 ref_k 及所有样本数 < 3 的稀有行业共同映射至参考组 0，其余有效行业映射到 1..G-1
                ref_pos = int(np.argmax(counts[valid_ks]))
                ref_k = int(valid_ks[ref_pos])
                grp_lut = np.zeros(max_id + 1, dtype=np.int32)
                nxt = 1
                for k_val in valid_ks.tolist():
                    if k_val != ref_k:
                        grp_lut[k_val] = nxt
                        nxt += 1
                g_ids = grp_lut[ind_arr]
                n_groups = nxt
        else:
            _, inv, counts = np.unique(ind_arr.astype(object), return_inverse=True, return_counts=True)
            valid_ks = np.flatnonzero(counts >= 3)
            if len(valid_ks) > 1 and n > n_base_cols + len(valid_ks) + 2:
                use_ind = True
                ref_pos = int(np.argmax(counts[valid_ks]))
                ref_k = int(valid_ks[ref_pos])
                grp_lut = np.zeros(len(counts), dtype=np.int32)
                nxt = 1
                for k_val in valid_ks.tolist():
                    if k_val != ref_k:
                        grp_lut[k_val] = nxt
                        nxt += 1
                g_ids = grp_lut[inv]
                n_groups = nxt

    if use_ind and g_ids is not None:
        g_cnt = np.bincount(g_ids, minlength=n_groups).astype(np.float64)
        y_dm = y - (np.bincount(g_ids, weights=y, minlength=n_groups) / g_cnt)[g_ids]
        if has_s and s_norm is not None:
            s_dm = s_norm - (np.bincount(g_ids, weights=s_norm, minlength=n_groups) / g_cnt)[g_ids]
            denom = float(np.dot(s_dm, s_dm))
            # 匹配 np.linalg.lstsq(..., rcond=1e-8) 秩截断（最大奇异值量级 <= sqrt(n)）
            if denom > 1e-16 * float(n):
                beta = float(np.dot(s_dm, y_dm)) / denom
                resid = y_dm - beta * s_dm
            else:
                resid = y_dm
        else:
            resid = y_dm
    else:
        y_dm = y - float(np.mean(y))
        if has_s and s_norm is not None:
            denom = float(np.dot(s_norm, s_norm))
            beta = float(np.dot(s_norm, y_dm)) / denom if denom > 1e-16 * float(n) else 0.0
            resid = y_dm - beta * s_norm
        else:
            resid = y_dm

    return resid - float(np.mean(resid))


def _build_market_section_indices(
    *,
    day_idx: np.ndarray,
    slot_id: np.ndarray,
    is_grid: np.ndarray,
    n_days: int,
    n_slots: int,
) -> tuple[dict[tuple[int, int, int], np.ndarray], list[np.ndarray]]:
    """一次性按 (is_w, day_idx, slot_id) 稳定排序建立全部截面索引，彻底消除每期限数百次全数组扫描。"""
    n = len(day_idx)
    if n == 0:
        return {}, [np.empty(0, dtype=np.int64) for _ in range(n_slots)]
    is_w = (~is_grid).astype(np.int8)
    # 构造复合单调键 key = ((is_w * n_days + d) * n_slots + s)，一次 stable argsort 分桶
    keys = (is_w.astype(np.int64) * int(n_days) + day_idx.astype(np.int64)) * int(n_slots) + slot_id.astype(np.int64)
    order = np.argsort(keys, kind="mergesort")
    sorted_keys = keys[order]
    change = np.flatnonzero(np.diff(sorted_keys) != 0) + 1
    starts = np.concatenate(([0], change))
    ends = np.concatenate((change, [n]))

    section_map: dict[tuple[int, int, int], np.ndarray] = {}
    grid_slot_parts: list[list[np.ndarray]] = [[] for _ in range(n_slots)]
    stride_d = int(n_slots)
    stride_w = int(n_days) * int(n_slots)
    for st, en in zip(starts.tolist(), ends.tolist()):
        kv = int(sorted_keys[st])
        w_v = kv // stride_w
        rem = kv - w_v * stride_w
        d_v = rem // stride_d
        s_v = rem - d_v * stride_d
        idx_arr = order[st:en]
        section_map[(w_v, d_v, s_v)] = idx_arr
        if w_v == 0 and 0 <= s_v < n_slots:
            grid_slot_parts[s_v].append(idx_arr)

    grid_by_slot = [
        (np.concatenate(parts) if parts else np.empty(0, dtype=np.int64))
        for parts in grid_slot_parts
    ]
    return section_map, grid_by_slot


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
    precomputed_grid_by_slot: Sequence[np.ndarray] | None = None,
) -> np.ndarray:
    """与 eval_kernel.compute_stock_ex_ante_vol_bp 逐位等价的向量化实现（仅网格行估波，唤醒行严格向后锚定到 grid_k）。"""
    grid_vol = np.full((n_days, n_slots, n_codes), float(initial_vol_bp), dtype=np.float64)
    g_mask = is_grid.astype(bool) if precomputed_grid_by_slot is None else None

    def _solve_one_slot(s: int) -> None:
        if precomputed_grid_by_slot is not None:
            s_idx = precomputed_grid_by_slot[s]
        else:
            assert g_mask is not None
            s_idx = np.flatnonzero(g_mask & (slot_id == s))
        if len(s_idx) == 0:
            return
        # 填充 (n_days, n_codes) 稀疏矩阵：单 (d, s, c) 至多一行
        y_mat = np.full((n_days, n_codes), np.nan, dtype=np.float64)
        m_mat = np.full((n_days, n_codes), n_days + 1, dtype=np.int32)
        y_mat[day_idx[s_idx], code_id[s_idx]] = gross_clean_bp[s_idx]
        m_mat[day_idx[s_idx], code_id[s_idx]] = maturity_day_idx[s_idx]

        # 预计算按已成熟样本基数缓存的截面平方和/标准差（单只长期停牌或退市股绝不击穿后续 20 日回看缓存！）
        day_has_obs = np.any(np.isfinite(y_mat), axis=1)
        day_fin_mask = np.isfinite(y_mat)
        day_fin_cnt = np.sum(day_fin_mask, axis=1)
        day_all_same_day = np.zeros(n_days, dtype=bool)
        day_sq_full = np.zeros((n_days, n_codes), dtype=np.float64)
        day_ok_full = np.zeros((n_days, n_codes), dtype=np.float64)
        day_std_full = np.full(n_days, np.nan, dtype=np.float64)
        for d in range(n_days):
            if not day_has_obs[d]:
                continue
            fin = day_fin_mask[d]
            same_d = fin & (m_mat[d] == d)
            if int(day_fin_cnt[d]) >= 2 and np.array_equal(fin, same_d):
                day_all_same_day[d] = True
                yv = y_mat[d, fin]
                yc = yv - float(np.median(yv))
                day_sq_full[d, fin] = yc * yc
                day_ok_full[d, fin] = 1.0
                day_std_full[d] = float(np.std(yc, ddof=1))

        # 对存在非当日成熟样本的日期，按 (d_prev, n_matured) 基数缓存（单调嵌套子集，基数唯一确定子集）
        partial_cache: dict[tuple[int, int], tuple[float, np.ndarray, np.ndarray]] = {}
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
                    sum_sq += day_sq_full[d_prev]
                    cnt_obs += day_ok_full[d_prev]
                    collected += 1
                else:
                    mat = day_fin_mask[d_prev] & (m_mat[d_prev] < d_cur)
                    n_mat = int(mat.sum())
                    if n_mat < 2:
                        continue
                    ck = (d_prev, n_mat)
                    cached = partial_cache.get(ck)
                    if cached is None:
                        yv = y_mat[d_prev, mat]
                        yc = yv - float(np.median(yv))
                        std_v = float(np.std(yc, ddof=1))
                        sq_arr = np.zeros(n_codes, dtype=np.float64)
                        ok_arr = np.zeros(n_codes, dtype=np.float64)
                        sq_arr[mat] = yc * yc
                        ok_arr[mat] = 1.0
                        cached = (std_v, sq_arr, ok_arr)
                        partial_cache[ck] = cached
                    std_v, sq_arr, ok_arr = cached
                    slot_stds.append(std_v)
                    sum_sq += sq_arr
                    cnt_obs += ok_arr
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

    if n_slots > 1 and len(day_idx) >= 50_000:
        with ThreadPoolExecutor(max_workers=min(8, n_slots)) as sv_pool:
            list(sv_pool.map(_solve_one_slot, range(n_slots)))
    else:
        for s in range(n_slots):
            _solve_one_slot(s)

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
    precomputed_sections: Mapping[tuple[int, int, int], np.ndarray] | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """与 eval_kernel.compute_clean_label 数学等价的高速截面行业+市值残差化及事前 20 日时段标准差标准化。"""
    n = len(day_idx)
    residual_bp = np.zeros(n, dtype=np.float64)
    if precomputed_sections is None:
        section_map, _ = _build_market_section_indices(
            day_idx=day_idx, slot_id=slot_id, is_grid=is_grid, n_days=n_days, n_slots=n_slots,
        )
    else:
        section_map = precomputed_sections

    sec_list = list(section_map.values())

    def _resid_chunk(chunk_secs: Sequence[np.ndarray]) -> None:
        for idx in chunk_secs:
            if len(idx) >= 5:
                residual_bp[idx] = _barra_residualize_section_fast(
                    gross_clean_bp[idx],
                    log_mcap[idx],
                    industry_id[idx],
                )
            else:
                y_sub = gross_clean_bp[idx]
                residual_bp[idx] = y_sub - float(np.mean(y_sub))

    if n >= 50_000 and len(sec_list) >= 32:
        n_w_cr = min(8, len(sec_list))
        step_cr = (len(sec_list) + n_w_cr - 1) // n_w_cr
        chunks_cr = [sec_list[i:i + step_cr] for i in range(0, len(sec_list), step_cr)]
        with ThreadPoolExecutor(max_workers=len(chunks_cr)) as cr_pool:
            list(cr_pool.map(_resid_chunk, chunks_cr))
    else:
        _resid_chunk(sec_list)

    # 仅按网格 (d, s) 的事前已成熟过去 20 日截面残差标准差标准化，唤醒行继承同日同 slot_id 的因果网格标准差
    slot_vol_grid = np.full((n_days, n_slots), float(initial_vol_bp), dtype=np.float64)

    def _solve_cr_slot(s: int) -> None:
        full_std_cache: dict[int, float] = {}
        card_std_cache: dict[tuple[int, int], float] = {}
        for d in range(n_days):
            idx = section_map.get((0, d, s))
            if idx is not None and len(idx) >= 2:
                if np.all(maturity_day_idx[idx] == d):
                    full_std_cache[d] = float(np.std(residual_bp[idx], ddof=1))
                else:
                    card_std_cache[(d, len(idx))] = float(np.std(residual_bp[idx], ddof=1))

        for d_cur in range(n_days):
            prior_vols: list[float] = []
            for d_prev in range(d_cur - 1, -1, -1):
                if d_prev in full_std_cache:
                    prior_vols.append(full_std_cache[d_prev])
                else:
                    p_idx = section_map.get((0, d_prev, s))
                    if p_idx is None:
                        continue
                    m_mask = maturity_day_idx[p_idx] < d_cur
                    n_mat = int(m_mask.sum())
                    if n_mat >= 2:
                        ck = (d_prev, n_mat)
                        sv = card_std_cache.get(ck)
                        if sv is None:
                            mat = p_idx[m_mask]
                            mr = _barra_residualize_section_fast(gross_clean_bp[mat], log_mcap[mat], industry_id[mat])
                            sv = float(np.std(mr, ddof=1))
                            card_std_cache[ck] = sv
                        prior_vols.append(sv)
                if len(prior_vols) >= lookback_days:
                    break
            slot_vol_grid[d_cur, s] = max(vol_floor_bp, float(np.mean(prior_vols))) if prior_vols else float(initial_vol_bp)

    if n >= 50_000 and n_slots > 1:
        with ThreadPoolExecutor(max_workers=min(8, n_slots)) as crs_pool:
            list(crs_pool.map(_solve_cr_slot, range(n_slots)))
    else:
        for s in range(n_slots):
            _solve_cr_slot(s)

    hist_vol = slot_vol_grid[day_idx, slot_id]
    standardized = residual_bp / hist_vol
    return residual_bp, hist_vol, standardized


def _build_section_q_basis(b_sub: np.ndarray) -> np.ndarray:
    """构造单截面上基座特征的正交基 Q（用于一次性投影残差化全部候选列）。"""
    n_rows = b_sub.shape[0]
    cols = [np.ones(n_rows, dtype=np.float64)]
    for j in range(b_sub.shape[1]):
        col = b_sub[:, j]
        fin = np.isfinite(col)
        if int(fin.sum()) < 10:
            continue
        med = float(np.median(col[fin]))
        col_f = col if fin.all() else np.where(fin, col, med)
        sd = float(np.std(col_f))
        if sd > 1e-9:
            cols.append((col_f - float(np.mean(col_f))) / sd)
    mat = np.column_stack(cols)
    q_basis, _ = np.linalg.qr(mat, mode="reduced")
    return q_basis


def _accumulate_section_orth_rankic(
    *,
    s_rows: np.ndarray,
    base_X: np.ndarray,
    cand_X: np.ndarray,
    y_resid: np.ndarray,
    day_ic_row: np.ndarray,
    day_cnt_row: np.ndarray,
) -> None:
    """在单截面 (d, s) 上批量正交化并累加各候选列的 RankIC（与原逐列实现数学逐位等价 atol <= 1e-12）。"""
    n_s = len(s_rows)
    if n_s < 20:
        return
    q_basis = _build_section_q_basis(base_X[s_rows].astype(np.float64, copy=False))
    f_sec = cand_X[s_rows].astype(np.float64, copy=False)
    y_sec = y_resid[s_rows]
    n_cand = f_sec.shape[1]

    fin_mat = np.isfinite(f_sec)
    all_fin_cols = np.flatnonzero(np.all(fin_mat, axis=0))

    # 1. 全有限列：一次性批量 BLAS 投影 + 共享完整截面 ry 秩向量
    if len(all_fin_cols) > 0:
        ry_full = rankdata(y_sec, method="average")
        ry_fc = ry_full - float(np.mean(ry_full))
        ry_fnorm = float(np.linalg.norm(ry_fc))
        if ry_fnorm > 1e-12 * math.sqrt(n_s):
            f_sub_all = f_sec[:, all_fin_cols]
            stds_all = np.std(f_sub_all, axis=0)
            active_pos = np.flatnonzero(stds_all > 1e-12)
            if len(active_pos) > 0:
                cols_act = all_fin_cols[active_pos]
                f_act = f_sub_all[:, active_pos]
                f_orth_all = f_act - q_basis @ (q_basis.T @ f_act)
                for k_i, j_col in enumerate(cols_act.tolist()):
                    fo = f_orth_all[:, k_i]
                    if float(np.std(fo)) <= 1e-12:
                        continue
                    rf = rankdata(fo, method="average")
                    rf_c = rf - float(np.mean(rf))
                    rf_norm = float(np.linalg.norm(rf_c))
                    if rf_norm > 1e-12 * math.sqrt(n_s):
                        ic = float(np.dot(rf_c, ry_fc) / (rf_norm * ry_fnorm))
                        if math.isfinite(ic):
                            day_ic_row[j_col] += ic
                            day_cnt_row[j_col] += 1

    # 2. 含 NaN 候选列：按有限掩码缓存 ry 秩向量（同类 L2/竞价列共享一次 rankdata(y)）
    partial_cols = np.flatnonzero(~np.all(fin_mat, axis=0))
    if len(partial_cols) > 0:
        ry_cache: dict[bytes, tuple[np.ndarray, float] | None] = {}
        for j_col in partial_cols.tolist():
            fin = fin_mat[:, j_col]
            n_fin = int(fin.sum())
            if n_fin < 20:
                continue
            fv = f_sec[:, j_col]
            f_med = float(np.median(fv[fin]))
            f_fill = np.where(fin, fv, f_med)
            if float(np.std(f_fill)) <= 1e-12:
                continue
            f_orth = f_fill - q_basis @ (q_basis.T @ f_fill)
            fo_fin = f_orth[fin]
            if float(np.std(fo_fin)) <= 1e-12:
                continue
            rf = rankdata(fo_fin, method="average")
            rf_c = rf - float(np.mean(rf))
            rf_norm = float(np.linalg.norm(rf_c))
            if rf_norm <= 1e-12 * math.sqrt(n_fin):
                continue
            key_b = fin.tobytes()
            if key_b not in ry_cache:
                ry = rankdata(y_sec[fin], method="average")
                ry_c = ry - float(np.mean(ry))
                ry_norm = float(np.linalg.norm(ry_c))
                ry_cache[key_b] = (ry_c, ry_norm) if ry_norm > 1e-12 * math.sqrt(n_fin) else None
            cached_ry = ry_cache[key_b]
            if cached_ry is not None:
                ry_c, ry_norm = cached_ry
                ic = float(np.dot(rf_c, ry_c) / (rf_norm * ry_norm))
                if math.isfinite(ic):
                    day_ic_row[j_col] += ic
                    day_cnt_row[j_col] += 1


def _finalize_admission_from_day_stats(
    *,
    tr_days_unique: list[int],
    n_train_rows: int,
    fin_cnt_total: np.ndarray,
    day_ic: np.ndarray,
    day_cnt: np.ndarray,
    cand_names: Sequence[str],
    train_days_str: Sequence[str],
    q_threshold: float = 0.05,
    t_threshold: float = 2.0,
    min_coverage: float = 0.05,
) -> tuple[list[str], dict[str, Any]]:
    """按日聚类 Newey-West HAC(lag=5) + BH-FDR 事前准入裁决（与参考 _ex_ante_fold_admission 逐位等价）。"""
    n_td = len(tr_days_unique)
    if n_train_rows < 500 or len(cand_names) == 0 or n_td < 10:
        return [], {"n_train_rows": int(n_train_rows), "admitted": [], "candidates": {}}
    td_strs = [train_days_str[d] for d in tr_days_unique]

    cand_stats: dict[str, dict[str, Any]] = {}
    p_vals: list[float] = []
    c_order: list[str] = []

    for j, name in enumerate(cand_names):
        cov = float(fin_cnt_total[j]) / float(n_train_rows)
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

        cnt_j = day_cnt[:, j]
        act = cnt_j > 0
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

        ic_series = np.divide(day_ic[:, j], cnt_j, out=np.zeros(n_td, dtype=np.float64), where=act)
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
        "n_train_rows": int(n_train_rows),
        "n_train_days": n_td,
        "first_train_day": td_strs[0],
        "last_train_day": td_strs[-1],
        "admitted_count": len(admitted),
        "admitted": admitted,
        "candidates": cand_stats,
    }


def _build_grid_valid_day_sections(
    *,
    day_idx: np.ndarray,
    slot_id: np.ndarray,
    base_grid_valid: np.ndarray,
    n_days: int,
    n_slots: int,
) -> tuple[list[np.ndarray], list[list[np.ndarray]]]:
    """一次性预构建有效网格行按 (day, slot) 稳定分桶索引（跨全部持有期与全部月折复用）。"""
    g_idx = np.flatnonzero(base_grid_valid)
    day_all_rows: list[np.ndarray] = [np.empty(0, dtype=np.int64) for _ in range(n_days)]
    day_slot_rows: list[list[np.ndarray]] = [[] for _ in range(n_days)]
    if len(g_idx) == 0:
        return day_all_rows, day_slot_rows
    keys = day_idx[g_idx].astype(np.int64) * int(n_slots) + slot_id[g_idx].astype(np.int64)
    order = np.argsort(keys, kind="mergesort")
    g_sorted = g_idx[order]
    k_sorted = keys[order]
    change = np.flatnonzero(np.diff(k_sorted) != 0) + 1
    starts = np.concatenate(([0], change))
    ends = np.concatenate((change, [len(g_sorted)]))

    day_parts: list[list[np.ndarray]] = [[] for _ in range(n_days)]
    stride_d = int(n_slots)
    for st, en in zip(starts.tolist(), ends.tolist()):
        d_v = int(k_sorted[st]) // stride_d
        seg = g_sorted[st:en]
        day_parts[d_v].append(seg)
        day_slot_rows[d_v].append(seg)
    for d_v in range(n_days):
        if day_parts[d_v]:
            day_all_rows[d_v] = np.concatenate(day_parts[d_v])
    return day_all_rows, day_slot_rows


class PrecomputedFoldAdmissionIndex:
    """A10 数学逐位等价加速版事前准入索引（按 (day, slot) 截面 + 折边界成熟跃迁建索引）：
    - 预先剔除 mat_day_both >= max(fold_fds) 的永不成熟/退市行，杜绝单只停牌或退市股击穿整日/整截面缓存；
    - 对每个 (day, slot) 截面按跨折成熟跃迁点仅计算唯一有效子集（99.8%+ 截面全 15 折仅算 1 次 QR+rankdata，
      并在 __init__ 内多线程并行计算），admit_fold(fd) 降为 O(n_days * n_cand) 毫秒级精确查询，零近似、零泄漏。
    """

    def __init__(
        self,
        *,
        day_all_rows: Sequence[np.ndarray],
        day_slot_rows: Sequence[Sequence[np.ndarray]],
        mat_day_both: np.ndarray,
        base_X: np.ndarray,
        cand_X: np.ndarray,
        cand_names: Sequence[str],
        y_resid: np.ndarray,
        train_days_str: Sequence[str],
        fold_first_day_indices: Sequence[int] | None = None,
        max_fold_first_day_idx: int | None = None,
        q_threshold: float = 0.05,
        t_threshold: float = 2.0,
        min_coverage: float = 0.05,
        n_workers: int = 8,
    ) -> None:
        self.day_all_rows = day_all_rows
        self.day_slot_rows = day_slot_rows
        self.mat_day_both = mat_day_both
        self.base_X = base_X
        self.cand_X = cand_X
        self.cand_names = tuple(str(c) for c in cand_names)
        self.y_resid = y_resid
        self.train_days_str = train_days_str
        self.q_threshold = q_threshold
        self.t_threshold = t_threshold
        self.min_coverage = min_coverage

        if fold_first_day_indices is not None:
            fds = sorted({int(x) for x in fold_first_day_indices if int(x) > 0})
        elif max_fold_first_day_idx is not None and int(max_fold_first_day_idx) > 0:
            fds = [int(max_fold_first_day_idx)]
        else:
            fds = []
        self.fold_fds = np.asarray(fds, dtype=np.int32)
        self.fd_to_fold_pos = {int(fd): i for i, fd in enumerate(fds)}
        self.n_folds = len(fds)
        self.n_pre_days = int(fds[-1]) if fds else 0

        n_cand = len(self.cand_names)
        self.fold_day_row_cnt = np.zeros((self.n_folds, self.n_pre_days), dtype=np.int64)
        self.fold_day_fin_cnt = np.zeros((self.n_folds, self.n_pre_days, n_cand), dtype=np.int64)
        self.static_day_ic = np.zeros((self.n_pre_days, n_cand), dtype=np.float64)
        self.static_day_cnt = np.zeros((self.n_pre_days, n_cand), dtype=np.int64)
        self.dyn_fold_day_ic = np.zeros((self.n_folds, self.n_pre_days, n_cand), dtype=np.float64)
        self.dyn_fold_day_cnt = np.zeros((self.n_folds, self.n_pre_days, n_cand), dtype=np.int64)

        self.total_sections_seen = 0
        self.static_sections_computed = 0
        self.dynamic_sections_computed = 0
        self.dynamic_subsets_computed = 0
        self.open_rows_filtered = 0
        self.admit_cache_hit_folds = 0
        self.admit_fallback_folds = 0

        if n_cand == 0 or self.n_pre_days == 0 or self.n_folds == 0:
            return

        max_fd = self.n_pre_days
        fold_fds_arr = self.fold_fds

        def _process_day(d: int) -> tuple[
            int,
            np.ndarray,
            np.ndarray,
            np.ndarray,
            np.ndarray,
            list[tuple[int, int, np.ndarray, np.ndarray]],
            int,
            int,
            int,
            int,
            int,
        ]:
            d_rows = day_all_rows[d]
            row_cnt_f = np.zeros(self.n_folds, dtype=np.int64)
            fin_cnt_f = np.zeros((self.n_folds, n_cand), dtype=np.int64)
            st_ic = np.zeros(n_cand, dtype=np.float64)
            st_cnt = np.zeros(n_cand, dtype=np.int64)
            dyn_entries: list[tuple[int, int, np.ndarray, np.ndarray]] = []
            if len(d_rows) == 0:
                return d, row_cnt_f, fin_cnt_f, st_ic, st_cnt, dyn_entries, 0, 0, 0, 0, 0

            d_first_fold = int(np.searchsorted(fold_fds_arr, d, side="right"))
            if d_first_fold >= self.n_folds:
                return d, row_cnt_f, fin_cnt_f, st_ic, st_cnt, dyn_entries, 0, 0, 0, 0, 0

            m_all = mat_day_both[d_rows]
            ever_mask = m_all < max_fd
            open_cnt = int(len(d_rows) - int(ever_mask.sum()))
            d_ever = d_rows[ever_mask]
            if len(d_ever) > 0:
                ek_all = np.maximum(
                    np.searchsorted(fold_fds_arr, m_all[ever_mask], side="right"),
                    d_first_fold,
                )
                cand_fin_ever = np.isfinite(cand_X[d_ever])
                for k_u in np.unique(ek_all).tolist():
                    km = ek_all == k_u
                    row_cnt_f[k_u] += int(km.sum())
                    fin_cnt_f[k_u] += np.sum(cand_fin_ever[km], axis=0)
                np.cumsum(row_cnt_f, out=row_cnt_f)
                np.cumsum(fin_cnt_f, axis=0, out=fin_cnt_f)

            sec_seen = 0
            st_secs = 0
            dyn_secs = 0
            dyn_subs = 0
            for s_rows in day_slot_rows[d]:
                sec_seen += 1
                m_s = mat_day_both[s_rows]
                s_ever = s_rows[m_s < max_fd]
                if len(s_ever) < 20:
                    continue
                ek_s = np.maximum(
                    np.searchsorted(fold_fds_arr, mat_day_both[s_ever], side="right"),
                    d_first_fold,
                )
                max_ek = int(ek_s.max())
                if max_ek == d_first_fold:
                    # 该截面有效子集跨全部后续折 100% 不变（即使原截面含永久停牌/退市股亦只算 1 次！）
                    _accumulate_section_orth_rankic(
                        s_rows=s_ever,
                        base_X=base_X,
                        cand_X=cand_X,
                        y_resid=y_resid,
                        day_ic_row=st_ic,
                        day_cnt_row=st_cnt,
                    )
                    st_secs += 1
                else:
                    # 仅对跨折边界真正发生新成熟样本跃迁的极少数截面按唯一跃迁点分段计算
                    dyn_secs += 1
                    u_ks = np.unique(ek_s).tolist()
                    for idx_k, kv in enumerate(u_ks):
                        next_k = u_ks[idx_k + 1] if (idx_k + 1) < len(u_ks) else self.n_folds
                        s_sub = s_ever[ek_s <= kv]
                        if len(s_sub) < 20:
                            continue
                        sub_ic = np.zeros(n_cand, dtype=np.float64)
                        sub_cnt = np.zeros(n_cand, dtype=np.int64)
                        _accumulate_section_orth_rankic(
                            s_rows=s_sub,
                            base_X=base_X,
                            cand_X=cand_X,
                            y_resid=y_resid,
                            day_ic_row=sub_ic,
                            day_cnt_row=sub_cnt,
                        )
                        dyn_entries.append((kv, next_k, sub_ic, sub_cnt))
                        dyn_subs += 1

            return d, row_cnt_f, fin_cnt_f, st_ic, st_cnt, dyn_entries, sec_seen, st_secs, dyn_secs, dyn_subs, open_cnt

        day_list = [d for d in range(self.n_pre_days) if len(day_all_rows[d]) > 0]
        eff_w = max(1, min(int(n_workers), len(day_list))) if day_list else 1
        if eff_w == 1:
            results = [_process_day(d) for d in day_list]
        else:
            with ThreadPoolExecutor(max_workers=eff_w) as pool:
                results = list(pool.map(_process_day, day_list))

        for (
            d,
            row_cnt_f,
            fin_cnt_f,
            st_ic,
            st_cnt,
            dyn_entries,
            sec_seen,
            st_secs,
            dyn_secs,
            dyn_subs,
            open_cnt,
        ) in results:
            self.fold_day_row_cnt[:, d] = row_cnt_f
            self.fold_day_fin_cnt[:, d, :] = fin_cnt_f
            self.static_day_ic[d] = st_ic
            self.static_day_cnt[d] = st_cnt
            for k_lo, k_hi, sub_ic, sub_cnt in dyn_entries:
                self.dyn_fold_day_ic[k_lo:k_hi, d, :] += sub_ic
                self.dyn_fold_day_cnt[k_lo:k_hi, d, :] += sub_cnt
            self.total_sections_seen += sec_seen
            self.static_sections_computed += st_secs
            self.dynamic_sections_computed += dyn_secs
            self.dynamic_subsets_computed += dyn_subs
            self.open_rows_filtered += open_cnt

    def admit_fold(self, fd: int) -> tuple[list[str], dict[str, Any]]:
        n_cand = len(self.cand_names)
        limit_d = min(int(fd), self.n_pre_days)
        if limit_d <= 0 or n_cand == 0:
            return [], {"n_train_rows": 0, "admitted": [], "candidates": {}}

        fold_pos = self.fd_to_fold_pos.get(int(fd))
        if fold_pos is not None:
            self.admit_cache_hit_folds += 1
            rc = self.fold_day_row_cnt[fold_pos, :limit_d]
            active_days = np.flatnonzero(rc > 0)
            if len(active_days) == 0:
                return [], {"n_train_rows": 0, "admitted": [], "candidates": {}}
            n_train_rows = int(rc[active_days].sum())
            fin_cnt_total = np.sum(self.fold_day_fin_cnt[fold_pos, active_days, :], axis=0)
            day_ic = self.static_day_ic[active_days] + self.dyn_fold_day_ic[fold_pos, active_days, :]
            day_cnt = self.static_day_cnt[active_days] + self.dyn_fold_day_cnt[fold_pos, active_days, :]
            return _finalize_admission_from_day_stats(
                tr_days_unique=active_days.tolist(),
                n_train_rows=n_train_rows,
                fin_cnt_total=fin_cnt_total,
                day_ic=day_ic,
                day_cnt=day_cnt,
                cand_names=self.cand_names,
                train_days_str=self.train_days_str,
                q_threshold=self.q_threshold,
                t_threshold=self.t_threshold,
                min_coverage=self.min_coverage,
            )

        # 未在预设 fold_first_day_indices 中的任意 fd 回退精确按截面对齐
        self.admit_fallback_folds += 1
        tr_days_unique: list[int] = []
        ic_rows: list[np.ndarray] = []
        cnt_rows: list[np.ndarray] = []
        fin_cnt_total = np.zeros(n_cand, dtype=np.int64)
        n_train_rows = 0
        for d in range(limit_d):
            d_rows = self.day_all_rows[d]
            if len(d_rows) == 0:
                continue
            d_rows_m = d_rows[self.mat_day_both[d_rows] < fd]
            if len(d_rows_m) == 0:
                continue
            tr_days_unique.append(d)
            n_train_rows += len(d_rows_m)
            fin_cnt_total += np.sum(np.isfinite(self.cand_X[d_rows_m]), axis=0)
            b_ic = np.zeros(n_cand, dtype=np.float64)
            b_cnt = np.zeros(n_cand, dtype=np.int64)
            for s_rows in self.day_slot_rows[d]:
                s_m = s_rows[self.mat_day_both[s_rows] < fd]
                if len(s_m) >= 20:
                    _accumulate_section_orth_rankic(
                        s_rows=s_m,
                        base_X=self.base_X,
                        cand_X=self.cand_X,
                        y_resid=self.y_resid,
                        day_ic_row=b_ic,
                        day_cnt_row=b_cnt,
                    )
            ic_rows.append(b_ic)
            cnt_rows.append(b_cnt)
        if not tr_days_unique:
            return [], {"n_train_rows": 0, "admitted": [], "candidates": {}}
        return _finalize_admission_from_day_stats(
            tr_days_unique=tr_days_unique,
            n_train_rows=n_train_rows,
            fin_cnt_total=fin_cnt_total,
            day_ic=np.vstack(ic_rows),
            day_cnt=np.vstack(cnt_rows),
            cand_names=self.cand_names,
            train_days_str=self.train_days_str,
            q_threshold=self.q_threshold,
            t_threshold=self.t_threshold,
            min_coverage=self.min_coverage,
        )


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
    """A10 硬实现参考口（独立供单测做数学等价性对拍基准）：严格在 train_mask 内做正交 RankIC + BH-FDR 事前准入。"""
    g_tr = train_mask & is_grid
    tr_idx = np.flatnonzero(g_tr)
    if len(tr_idx) < 500 or cand_X.shape[1] == 0:
        return [], {"n_train_rows": int(len(tr_idx)), "admitted": [], "candidates": {}}

    tr_days_unique = sorted({int(d) for d in day_idx[tr_idx]})
    if len(tr_days_unique) < 10:
        return [], {"n_train_rows": int(len(tr_idx)), "admitted": [], "candidates": {}}
    d_to_pos = {d: i for i, d in enumerate(tr_days_unique)}
    n_td = len(tr_days_unique)
    td_strs = [train_days_str[d] for d in tr_days_unique]

    sections: list[tuple[int, np.ndarray, np.ndarray]] = []
    for d in tr_days_unique:
        d_rows = tr_idx[day_idx[tr_idx] == d]
        for s in np.unique(slot_id[d_rows]):
            s_rows = d_rows[slot_id[d_rows] == s]
            if len(s_rows) < 20:
                continue
            q_basis = _build_section_q_basis(base_X[s_rows].astype(np.float64, copy=False))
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


def _pa_col(tbl: pa.Table, name: str, dtype: Any) -> np.ndarray:
    """直接从 PyArrow Table 零/少拷贝提取 1D NumPy 列，避免 425 日全表转 pandas DataFrame 开销。"""
    arr = tbl.column(name).to_numpy(zero_copy_only=False)
    return arr.astype(dtype, copy=False)


def _compute_col_med_sd_lowmem(
    X_full: np.ndarray,
    tr_idx: np.ndarray,
    col_indices: Sequence[int] | None = None,
    *,
    n_workers: int = 8,
) -> tuple[np.ndarray, np.ndarray]:
    """逐列多线程计算训练折稳健中位数与标准差，零全矩阵 float64 副本，与 np.nanmedian+np.std 数学等价。"""
    cols = list(range(X_full.shape[1])) if col_indices is None else list(col_indices)
    p = len(cols)
    med = np.zeros(p, dtype=np.float64)
    sd = np.ones(p, dtype=np.float64)
    n_tr = len(tr_idx)
    if n_tr == 0 or p == 0:
        return med, sd

    def _one_col(src_j: int) -> tuple[float, float]:
        # 对 Fortran 列主序矩阵先取零拷贝 1D 连续列视图再按 tr_idx 切片，消除行主序跨步缓存抖动
        col_view = X_full[:, src_j]
        col = col_view[tr_idx]
        fin = np.isfinite(col)
        if fin.any():
            m_val = float(np.median(col[fin]))
            col64 = col.astype(np.float64, copy=False) if fin.all() else np.where(fin, col, m_val).astype(np.float64, copy=False)
        else:
            m_val = 0.0
            col64 = np.zeros(n_tr, dtype=np.float64)
        s_val = float(np.std(col64))
        return m_val, (s_val if s_val > 1e-8 else 1.0)

    eff_w = max(1, min(int(n_workers), p))
    if eff_w == 1 or n_tr < 50_000:
        res = [_one_col(j) for j in cols]
    else:
        with ThreadPoolExecutor(max_workers=eff_w) as pool:
            res = list(pool.map(_one_col, cols))
    for out_j, (mv, sv) in enumerate(res):
        med[out_j] = mv
        sd[out_j] = sv
    return med, sd


def _standardize_slice(
    X_full: np.ndarray,
    row_idx: np.ndarray,
    med: np.ndarray,
    sd: np.ndarray,
    col_indices: Sequence[int] | None = None,
) -> np.ndarray:
    if X_full.flags.f_contiguous:
        cols = list(range(X_full.shape[1])) if col_indices is None else list(col_indices)
        out = np.empty((len(row_idx), len(cols)), dtype=np.float64)
        for out_j, src_j in enumerate(cols):
            c_sub = X_full[:, src_j][row_idx]
            x64 = np.where(np.isfinite(c_sub), c_sub, med[out_j]).astype(np.float64, copy=False)
            out[:, out_j] = np.clip((x64 - med[out_j]) / sd[out_j], -5.0, 5.0)
        return out
    sub = X_full[row_idx] if col_indices is None else X_full[row_idx][:, col_indices]
    x64 = np.where(np.isfinite(sub), sub, med).astype(np.float64, copy=False)
    return np.clip((x64 - med) / sd, -5.0, 5.0)


def _fit_hazard_model_from_standardized(
    Xt_z_sub: np.ndarray,
    y_lock_all: np.ndarray,
    y_lock_sub: np.ndarray,
    y_loss_bp_all: np.ndarray,
) -> tuple[LogisticRegression | None, IsotonicRegression | None, float, float]:
    n_tr = len(y_lock_all)
    p = Xt_z_sub.shape[1]
    y_bin_all = y_lock_all.astype(bool)
    n_pos = int(y_bin_all.sum())
    if n_tr < 200 or p == 0 or n_pos < 10 or n_pos == n_tr:
        base_p = float(n_pos) / max(1, n_tr)
        cond_loss = float(np.mean(np.maximum(0.0, -y_loss_bp_all[y_bin_all]))) if n_pos > 0 else 0.0
        return None, None, float(np.clip(base_p, 0.0, 1.0)), cond_loss

    cond_loss = float(np.mean(np.maximum(0.0, -y_loss_bp_all[y_bin_all])))
    yb_fit = y_lock_sub.astype(bool)
    if int(yb_fit.sum()) < 5 or int(yb_fit.sum()) == len(yb_fit):
        base_p = float(n_pos) / float(n_tr)
        return None, None, float(np.clip(base_p, 0.0, 1.0)), cond_loss

    clf = LogisticRegression(C=0.2, max_iter=100, solver="lbfgs")
    clf.fit(Xt_z_sub, yb_fit.astype(np.int32))
    raw_tr = clf.predict_proba(Xt_z_sub)[:, 1]
    iso = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip")
    iso.fit(raw_tr, yb_fit.astype(np.float64))
    return clf, iso, float(np.clip(float(n_pos) / float(n_tr), 0.0, 1.0)), cond_loss


def _fit_hazard_from_standardized(
    Xt_z_sub: np.ndarray,
    Xp_z: np.ndarray,
    y_lock_all: np.ndarray,
    y_lock_sub: np.ndarray,
    y_loss_bp_all: np.ndarray,
) -> tuple[np.ndarray, float]:
    clf, iso, fallback_p, cond_loss = _fit_hazard_model_from_standardized(
        Xt_z_sub, y_lock_all, y_lock_sub, y_loss_bp_all
    )
    if clf is None or iso is None:
        return np.full(len(Xp_z), fallback_p, dtype=np.float64), cond_loss
    raw_te = clf.predict_proba(Xp_z)[:, 1]
    return np.clip(iso.predict(raw_te), 0.0, 1.0), cond_loss


def _fill_std_chunk(
    X_src: np.ndarray,
    row_idx: np.ndarray,
    med: np.ndarray,
    sd: np.ndarray,
    s_buf: np.ndarray,
    z_buf: np.ndarray,
    f_buf: np.ndarray,
    col_indices: Sequence[int] | None = None,
    s_full_buf: np.ndarray | None = None,
) -> None:
    """零 mmap 复用 L3 缓存缓冲区的就地标准化（与 _standardize_slice 0-ULP 逐位等价）。"""
    if col_indices is None:
        np.take(X_src, row_idx, axis=0, out=s_buf)
    else:
        assert s_full_buf is not None
        np.take(X_src, row_idx, axis=0, out=s_full_buf)
        for out_j, src_j in enumerate(col_indices):
            s_buf[:, out_j] = s_full_buf[:, src_j]
    np.isfinite(s_buf, out=f_buf)
    z_buf[:] = med
    np.copyto(z_buf, s_buf, where=f_buf)
    np.subtract(z_buf, med, out=z_buf)
    np.divide(z_buf, sd, out=z_buf)
    np.clip(z_buf, -5.0, 5.0, out=z_buf)


_SIGN_MASK_U32 = np.uint32(0x80000000)
_ALL_ONES_U32 = np.uint32(0xFFFFFFFF)


def _float32_to_sortable_uint32(x: np.ndarray) -> np.ndarray:
    xc = np.ascontiguousarray(x + np.float32(0.0), dtype=np.float32)
    u = xc.view(np.uint32)
    mask = np.where((u & _SIGN_MASK_U32) != 0, _ALL_ONES_U32, _SIGN_MASK_U32)
    return u ^ mask


def _sortable_uint32_to_float32(s: np.ndarray) -> np.ndarray:
    sc = np.ascontiguousarray(s, dtype=np.uint32)
    mask = np.where((sc & _SIGN_MASK_U32) != 0, _SIGN_MASK_U32, _ALL_ONES_U32)
    return (sc ^ mask).view(np.float32)


def _exact_f32_kth_from_sorted_minus_excl(
    sorted_buckets: Sequence[np.ndarray],
    excl_sorted: np.ndarray,
    ks: Sequence[int],
) -> np.ndarray:
    """在已排序 float32 月块集合（扣除少量跨折未成熟排除行 excl_sorted）上经 32 位保序二分求 0-ULP 精确序统计量。"""
    non_empty = [b for b in sorted_buckets if len(b) > 0]
    n_k = len(ks)
    ks_arr = np.asarray(ks, dtype=np.int64)
    min_f = min(np.float32(b[0]) for b in non_empty)
    max_f = max(np.float32(b[-1]) for b in non_empty)
    if min_f == max_f:
        return np.full(n_k, min_f, dtype=np.float32)
    min_u = _float32_to_sortable_uint32(np.array([min_f], dtype=np.float32))[0]
    max_u = _float32_to_sortable_uint32(np.array([max_f], dtype=np.float32))[0]
    lo_u = np.full(n_k, min_u, dtype=np.uint32)
    hi_u = np.full(n_k, max_u, dtype=np.uint32)
    has_excl = len(excl_sorted) > 0
    for _ in range(32):
        active = lo_u < hi_u
        if not np.any(active):
            break
        act_idx = np.flatnonzero(active)
        mid_u = lo_u[act_idx] + ((hi_u[act_idx] - lo_u[act_idx]) >> np.uint32(1))
        mid_f = _sortable_uint32_to_float32(mid_u)
        cnt = np.zeros(len(act_idx), dtype=np.int64)
        for b in non_empty:
            cnt += np.searchsorted(b, mid_f, side="right")
        if has_excl:
            cnt -= np.searchsorted(excl_sorted, mid_f, side="right")
        go_left = cnt > ks_arr[act_idx]
        hi_u[act_idx[go_left]] = mid_u[go_left]
        lo_u[act_idx[~go_left]] = mid_u[~go_left] + np.uint32(1)
    return _sortable_uint32_to_float32(lo_u) + np.float32(0.0)


class _MonthlyBucketMedSdCache:
    """跨持有期复用静态特征列的精确月桶排序缓存（0-ULP 匹配 np.median + 双精度 std），消除跨 6 期限 6x 重复排序。"""

    def __init__(
        self,
        X_mat: np.ndarray,
        bucket_indices: Sequence[np.ndarray],
        *,
        n_workers: int = 10,
    ) -> None:
        self.n_folds = len(bucket_indices)
        self.p = int(X_mat.shape[1])
        self._cols: list[tuple[list[np.ndarray], np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]] = []
        if self.n_folds == 0 or self.p == 0:
            return

        def _build_col(j: int) -> tuple[int, tuple[list[np.ndarray], np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]]:
            col_f32 = np.ascontiguousarray(X_mat[:, j], dtype=np.float32)
            s_buckets: list[np.ndarray] = []
            b_n_tot = np.zeros(self.n_folds, dtype=np.int64)
            b_n_fin = np.zeros(self.n_folds, dtype=np.int64)
            b_sum_d = np.zeros(self.n_folds, dtype=np.float64)
            b_sum_d2 = np.zeros(self.n_folds, dtype=np.float64)
            shift_c = 0.0
            shift_set = False
            for b_i, b_idx in enumerate(bucket_indices):
                b_n_tot[b_i] = len(b_idx)
                if len(b_idx) == 0:
                    s_buckets.append(np.empty(0, dtype=np.float32))
                    continue
                vals = col_f32[b_idx]
                fin = np.isfinite(vals)
                v_fin = vals[fin] + np.float32(0.0) if not fin.all() else (vals + np.float32(0.0))
                if len(v_fin) == 0:
                    s_buckets.append(np.empty(0, dtype=np.float32))
                    continue
                sv = np.sort(v_fin)
                s_buckets.append(sv)
                b_n_fin[b_i] = len(sv)
                if not shift_set:
                    shift_c = float(sv[len(sv) // 2])
                    shift_set = True
                d64 = sv.astype(np.float64) - shift_c
                b_sum_d[b_i] = float(np.sum(d64))
                b_sum_d2[b_i] = float(np.dot(d64, d64))
            return j, (
                s_buckets,
                np.cumsum(b_n_tot),
                np.cumsum(b_n_fin),
                np.cumsum(b_sum_d),
                np.cumsum(b_sum_d2),
                shift_c,
            )

        eff_w = max(1, min(int(n_workers), self.p))
        if eff_w == 1:
            built = [_build_col(j) for j in range(self.p)]
        else:
            with ThreadPoolExecutor(max_workers=eff_w) as pool:
                built = list(pool.map(_build_col, range(self.p)))
        built.sort(key=lambda item: item[0])
        self._cols = [item[1] for item in built]

    def query_by_excl(
        self,
        X_mat: np.ndarray,
        excl_indices_by_fold: Sequence[np.ndarray],
        *,
        n_workers: int = 10,
    ) -> tuple[np.ndarray, np.ndarray]:
        med_all = np.zeros((self.n_folds, self.p), dtype=np.float64)
        sd_all = np.ones((self.n_folds, self.p), dtype=np.float64)
        if self.n_folds == 0 or self.p == 0:
            return med_all, sd_all

        def _query_col(j: int) -> tuple[int, np.ndarray, np.ndarray]:
            s_buckets, cum_tot, cum_fin, cum_d, cum_d2, shift_c = self._cols[j]
            col_ref = X_mat[:, j]
            med_col = np.zeros(self.n_folds, dtype=np.float64)
            sd_col = np.ones(self.n_folds, dtype=np.float64)
            for k_f in range(self.n_folds):
                e_idx = excl_indices_by_fold[k_f]
                if len(e_idx) > 0:
                    ev = np.asarray(col_ref[e_idx], dtype=np.float32)
                    efin = np.isfinite(ev)
                    ev_fin = np.sort(ev[efin] + np.float32(0.0)) if efin.any() else np.empty(0, dtype=np.float32)
                    e_tot = len(e_idx)
                else:
                    ev_fin = np.empty(0, dtype=np.float32)
                    e_tot = 0

                n_tot = int(cum_tot[k_f]) - e_tot
                n_fin = int(cum_fin[k_f]) - len(ev_fin)
                if n_tot <= 0 or n_fin <= 0:
                    med_col[k_f] = 0.0
                    sd_col[k_f] = 1.0
                    continue

                if n_fin % 2 == 1:
                    mv_f32 = _exact_f32_kth_from_sorted_minus_excl(s_buckets[:k_f + 1], ev_fin, [n_fin // 2])[0]
                    m_val = float(mv_f32)
                else:
                    pair = _exact_f32_kth_from_sorted_minus_excl(
                        s_buckets[:k_f + 1], ev_fin, [n_fin // 2 - 1, n_fin // 2]
                    )
                    m_val = float((pair[0] + pair[1]) * np.float32(0.5))

                if len(ev_fin) > 0:
                    ed = ev_fin.astype(np.float64) - shift_c
                    s_d = float(cum_d[k_f]) - float(np.sum(ed))
                    s_d2 = float(cum_d2[k_f]) - float(np.dot(ed, ed))
                else:
                    s_d = float(cum_d[k_f])
                    s_d2 = float(cum_d2[k_f])

                n_nan = n_tot - n_fin
                md = m_val - shift_c
                tot_d = s_d + float(n_nan) * md
                tot_d2 = s_d2 + float(n_nan) * (md * md)
                mean_d = tot_d / float(n_tot)
                var = max(0.0, tot_d2 / float(n_tot) - mean_d * mean_d)
                s_val = math.sqrt(var)
                med_col[k_f] = m_val
                sd_col[k_f] = s_val if s_val > 1e-8 else 1.0
            return j, med_col, sd_col

        eff_w = max(1, min(int(n_workers), self.p))
        if eff_w == 1:
            res = [_query_col(j) for j in range(self.p)]
        else:
            with ThreadPoolExecutor(max_workers=eff_w) as pool:
                res = list(pool.map(_query_col, range(self.p)))
        for j, mc, sc in res:
            med_all[:, j] = mc
            sd_all[:, j] = sc
        return med_all, sd_all


def _precompute_exact_med_sd_by_fold(
    X_mat: np.ndarray,
    bucket_indices: Sequence[np.ndarray],
    excl_indices_by_fold: Sequence[np.ndarray],
    *,
    n_workers: int = 8,
) -> tuple[np.ndarray, np.ndarray]:
    """一次按月桶排序 + 平移双精度方差预计算全部月折的精确 (med, sd)（0-ULP 匹配 np.median，atol<1e-12 匹配 np.std，零常驻内存）。"""
    cache = _MonthlyBucketMedSdCache(X_mat, bucket_indices, n_workers=n_workers)
    return cache.query_by_excl(X_mat, excl_indices_by_fold, n_workers=n_workers)


def _lookup_f5_settlement_sparse(
    f5_tables: Any,
    *,
    side_tag: str,
    need_mask: np.ndarray,
    day_idx: np.ndarray,
    t_exit_ns: np.ndarray,
    code_id: np.ndarray,
    default_px: np.ndarray,
    ckpt_times_ns: np.ndarray,
    cum_adj: np.ndarray,
    terminal_mark_unadj: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """仅对真正需要 F5 顺延清算的稀疏锁死/无量行 (~2-4%) 调用 lookup_f5_settlement，避免 3,100 万行全量查表。"""
    n = len(day_idx)
    out_day = day_idx.astype(np.int32, copy=True)
    out_clk = t_exit_ns.astype(np.int64, copy=True)
    out_clean = default_px.astype(np.float64, copy=True)
    out_exec = default_px.astype(np.float64, copy=True)
    idx = np.flatnonzero(need_mask)
    if len(idx) > 0:
        d_s, c_s, cl_s, ex_s = lookup_f5_settlement(
            f5_tables,
            side_tag=side_tag,
            day_idx=day_idx[idx],
            t_exit_ns=t_exit_ns[idx],
            code_id=code_id[idx],
            ckpt_times_ns=ckpt_times_ns,
            cum_adj=cum_adj,
            terminal_mark_unadj=terminal_mark_unadj,
        )
        out_day[idx] = d_s
        out_clk[idx] = c_s
        out_clean[idx] = cl_s
        out_exec[idx] = ex_s
    return out_day, out_clk, out_clean, out_exec


def _fit_predict_fold_models_fast(
    *,
    base_X: np.ndarray,
    cand_X: np.ndarray,
    haz_extra_X: np.ndarray,
    haz_base_idx: Sequence[int],
    adm_idx: Sequence[int],
    tr_idx: np.ndarray,
    te_idx: np.ndarray,
    y_std: np.ndarray,
    buy_f5_def: np.ndarray,
    sell_f5_def: np.ndarray,
    buy_gross_bp: np.ndarray,
    sell_gross_bp: np.ndarray,
    ridge_alpha: float = 100.0,
    tree_weight: float = 0.40,
    max_tree_train_rows: int = 350_000,
    max_hazard_train_rows: int = 300_000,
    chunk_rows: int = 32_768,
    precomputed_med_sd: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None,
    timings: dict[str, float] | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, float, float]:
    """零 mmap_lock 竞争的 L3 缓存就地分块精确正规方程 + 单遍分块测试打分（与原独立调用 0-ULP/1e-12 逐位等价）。"""
    n_tr = len(tr_idx)
    n_te = len(te_idx)
    p_base = base_X.shape[1]
    adm_list = [int(j) for j in adm_idx]
    p_adm = len(adm_list)
    haz_b_list = [int(j) for j in haz_base_idx]
    p_hb = len(haz_b_list)
    p_hx = haz_extra_X.shape[1]

    # 1. 优先复用预计算的 0-ULP 精确月桶 (med, sd)，否则回退逐列低内存计算
    _t0 = time.monotonic()
    if precomputed_med_sd is not None:
        med_b, sd_b, med_cand_all, sd_cand_all, med_hx, sd_hx = precomputed_med_sd
        med_a = med_cand_all[adm_list] if p_adm > 0 else np.zeros(0, dtype=np.float64)
        sd_a = sd_cand_all[adm_list] if p_adm > 0 else np.ones(0, dtype=np.float64)
    else:
        med_b, sd_b = _compute_col_med_sd_lowmem(base_X, tr_idx)
        med_a, sd_a = _compute_col_med_sd_lowmem(cand_X, tr_idx, adm_list) if p_adm > 0 else (np.zeros(0), np.ones(0))
        med_hx, sd_hx = _compute_col_med_sd_lowmem(haz_extra_X, tr_idx)
    if timings is not None:
        timings["med_sd"] = timings.get("med_sd", 0.0) + (time.monotonic() - _t0)

    # 2. L3 缓存常驻 32k 就地缓冲区累计精确 Ridge 正规方程（彻底消除 >128KB mmap/munmap 与内核 TLB shootdown！）
    _t1 = time.monotonic()
    y_tr_all = np.empty(n_tr, dtype=np.float64)
    np.take(y_std, tr_idx, out=y_tr_all)
    np.clip(y_tr_all, -6.0, 6.0, out=y_tr_all)
    y_mean = float(np.mean(y_tr_all))
    reg = float(ridge_alpha) * max(1.0, float(n_tr) / 10_000.0)

    gram_bb = np.zeros((p_base, p_base), dtype=np.float64)
    rhs_b = np.zeros(p_base, dtype=np.float64)
    gram_ba = np.zeros((p_base, p_adm), dtype=np.float64) if p_adm > 0 else None
    gram_aa = np.zeros((p_adm, p_adm), dtype=np.float64) if p_adm > 0 else None
    rhs_a = np.zeros(p_adm, dtype=np.float64) if p_adm > 0 else None

    cs_tr = max(1, min(int(chunk_rows), max(1, n_tr)))
    cs_te = max(1, min(int(chunk_rows), max(1, n_te)))
    cs = max(cs_tr, cs_te)
    sb_dtype = np.float32 if base_X.dtype == np.float32 else np.float64
    sb_buf = np.empty((cs, p_base), dtype=sb_dtype)
    zb_buf = np.empty((cs, p_base), dtype=np.float64)
    fb_buf = np.empty((cs, p_base), dtype=bool)
    yc_buf = np.empty(cs_tr, dtype=np.float64)

    sa_full_buf: np.ndarray | None = None
    sa_buf: np.ndarray | None = None
    za_buf: np.ndarray | None = None
    fa_buf: np.ndarray | None = None
    if p_adm > 0:
        sa_dtype = np.float32 if cand_X.dtype == np.float32 else np.float64
        sa_full_buf = np.empty((cs, cand_X.shape[1]), dtype=sa_dtype)
        sa_buf = np.empty((cs, p_adm), dtype=sa_dtype)
        za_buf = np.empty((cs, p_adm), dtype=np.float64)
        fa_buf = np.empty((cs, p_adm), dtype=bool)

    for st in range(0, n_tr, cs_tr):
        en = min(n_tr, st + cs_tr)
        m = en - st
        c_idx = tr_idx[st:en]
        zb = zb_buf[:m]
        _fill_std_chunk(base_X, c_idx, med_b, sd_b, sb_buf[:m], zb, fb_buf[:m])
        yc = yc_buf[:m]
        np.subtract(y_tr_all[st:en], y_mean, out=yc)
        gram_bb += zb.T @ zb
        rhs_b += zb.T @ yc
        if p_adm > 0 and gram_ba is not None and gram_aa is not None and rhs_a is not None:
            assert sa_buf is not None and za_buf is not None and fa_buf is not None and sa_full_buf is not None
            za = za_buf[:m]
            _fill_std_chunk(
                cand_X, c_idx, med_a, sd_a, sa_buf[:m], za, fa_buf[:m],
                col_indices=adm_list, s_full_buf=sa_full_buf[:m],
            )
            gram_ba += zb.T @ za
            gram_aa += za.T @ za
            rhs_a += za.T @ yc

    # 解 Arm 0 与 Arm 1 Ridge 权重
    gram_0 = gram_bb.copy()
    gram_0[np.diag_indices(p_base)] += reg
    try:
        w0 = np.linalg.solve(gram_0, rhs_b)
    except np.linalg.LinAlgError:
        w0, *_ = np.linalg.lstsq(gram_0, rhs_b, rcond=1e-8)

    w1_b: np.ndarray | None = None
    w1_a: np.ndarray | None = None
    w1: np.ndarray | None = None
    if p_adm > 0 and gram_ba is not None and gram_aa is not None and rhs_a is not None:
        p_tot = p_base + p_adm
        gram_1 = np.empty((p_tot, p_tot), dtype=np.float64)
        gram_1[:p_base, :p_base] = gram_bb
        gram_1[:p_base, p_base:] = gram_ba
        gram_1[p_base:, :p_base] = gram_ba.T
        gram_1[p_base:, p_base:] = gram_aa
        gram_1[np.diag_indices(p_tot)] += reg
        rhs_1 = np.concatenate([rhs_b, rhs_a])
        try:
            w1 = np.linalg.solve(gram_1, rhs_1)
        except np.linalg.LinAlgError:
            w1, *_ = np.linalg.lstsq(gram_1, rhs_1, rcond=1e-8)
        w1_b = w1[:p_base]
        w1_a = w1[p_base:]
    if timings is not None:
        timings["ridge"] = timings.get("ridge", 0.0) + (time.monotonic() - _t1)

    # 3. 确定性等距抽样拟合双臂浅树残差（350k 行小矩阵，零全量测试矩阵复制）
    _t2 = time.monotonic()
    if n_tr > max_tree_train_rows:
        step_t = max(1, n_tr // max_tree_train_rows)
        sub_pos_t = np.arange(0, n_tr, step_t, dtype=np.int64)[:max_tree_train_rows]
    else:
        sub_pos_t = np.arange(0, n_tr, dtype=np.int64)
    sub_idx_t = tr_idx[sub_pos_t]
    zb_sub = _standardize_slice(base_X, sub_idx_t, med_b, sd_b)
    y_sub_t = y_tr_all[sub_pos_t]
    r_tree_0 = y_sub_t - (y_mean + zb_sub @ w0)

    tree0 = HistGradientBoostingRegressor(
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
    tree0.fit(zb_sub.astype(np.float32, copy=False), r_tree_0)

    tree1: HistGradientBoostingRegressor | None = None
    if p_adm > 0 and w1 is not None:
        za_sub = _standardize_slice(cand_X, sub_idx_t, med_a, sd_a, adm_list)
        z1_sub = np.hstack([zb_sub, za_sub])
        r_tree_1 = y_sub_t - (y_mean + z1_sub @ w1)
        tree1 = HistGradientBoostingRegressor(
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
        tree1.fit(z1_sub.astype(np.float32, copy=False), r_tree_1)
        del za_sub, z1_sub
    del zb_sub, y_tr_all
    if timings is not None:
        timings["tree"] = timings.get("tree", 0.0) + (time.monotonic() - _t2)

    # 4. 拟合四路尾部锁死 Hazard 模型（仅 300k 抽样行，不构造任何全量测试 Hazard 矩阵）
    _t3 = time.monotonic()
    if n_tr > max_hazard_train_rows:
        step_h = max(1, n_tr // max_hazard_train_rows)
        sub_pos_h = np.arange(0, n_tr, step_h, dtype=np.int64)[:max_hazard_train_rows]
    else:
        sub_pos_h = np.arange(0, n_tr, dtype=np.int64)
    sub_idx_h = tr_idx[sub_pos_h]

    hz_b_sub = np.hstack([
        _standardize_slice(base_X, sub_idx_h, med_b[haz_b_list], sd_b[haz_b_list], haz_b_list),
        _standardize_slice(haz_extra_X, sub_idx_h, med_hx, sd_hx),
    ])
    y_buy_all = buy_f5_def[tr_idx]
    y_sell_all = sell_f5_def[tr_idx]
    g_buy_all = buy_gross_bp[tr_idx]
    g_sell_all = sell_gross_bp[tr_idx]

    clf_0b, iso_0b, fb_0b, lb = _fit_hazard_model_from_standardized(hz_b_sub, y_buy_all, y_buy_all[sub_pos_h], g_buy_all)
    clf_0s, iso_0s, fb_0s, ls = _fit_hazard_model_from_standardized(hz_b_sub, y_sell_all, y_sell_all[sub_pos_h], g_sell_all)

    clf_1b = iso_1b = clf_1s = iso_1s = None
    fb_1b = fb_0b
    fb_1s = fb_0s
    if p_adm > 0:
        hz_1_sub = np.hstack([hz_b_sub, _standardize_slice(cand_X, sub_idx_h, med_a, sd_a, adm_list)])
        clf_1b, iso_1b, fb_1b, _ = _fit_hazard_model_from_standardized(hz_1_sub, y_buy_all, y_buy_all[sub_pos_h], g_buy_all)
        clf_1s, iso_1s, fb_1s, _ = _fit_hazard_model_from_standardized(hz_1_sub, y_sell_all, y_sell_all[sub_pos_h], g_sell_all)
        del hz_1_sub
    del hz_b_sub, y_buy_all, y_sell_all, g_buy_all, g_sell_all

    # 5. 单遍 L3 缓存分块完成测试折全部模型（Ridge + 浅树 + 4 路 Hazard）打分，零 >32MB 临时矩阵分配！
    pred_0 = np.empty(n_te, dtype=np.float64)
    pred_1 = np.empty(n_te, dtype=np.float64) if p_adm > 0 else np.empty(0, dtype=np.float64)
    p0_b = np.full(n_te, fb_0b, dtype=np.float64)
    p0_s = np.full(n_te, fb_0s, dtype=np.float64)
    p1_b = np.full(n_te, fb_1b, dtype=np.float64) if p_adm > 0 else p0_b
    p1_s = np.full(n_te, fb_1s, dtype=np.float64) if p_adm > 0 else p0_s

    need_h0 = (clf_0b is not None) or (clf_0s is not None)
    need_h1 = p_adm > 0 and ((clf_1b is not None) or (clf_1s is not None))
    need_hx = (need_h0 or need_h1) and (p_hx > 0)

    zb_f32_buf = np.empty((cs_te, p_base), dtype=np.float32)
    z1_f32_buf = np.empty((cs_te, p_base + p_adm), dtype=np.float32) if p_adm > 0 else None
    sh_buf = np.empty((cs_te, p_hx), dtype=(np.float32 if haz_extra_X.dtype == np.float32 else np.float64)) if need_hx else None
    zh_buf = np.empty((cs_te, p_hx), dtype=np.float64) if need_hx else None
    fh_buf = np.empty((cs_te, p_hx), dtype=bool) if need_hx else None
    hz_b_buf = np.empty((cs_te, p_hb + p_hx), dtype=np.float64) if (need_h0 or need_h1) else None
    hz_1_buf = np.empty((cs_te, p_hb + p_hx + p_adm), dtype=np.float64) if need_h1 else None
    tw = float(tree_weight)

    for st in range(0, n_te, cs_te):
        en = min(n_te, st + cs_te)
        m = en - st
        c_idx = te_idx[st:en]
        zb = zb_buf[:m]
        _fill_std_chunk(base_X, c_idx, med_b, sd_b, sb_buf[:m], zb, fb_buf[:m])
        zb_f32 = zb_f32_buf[:m]
        np.copyto(zb_f32, zb, casting="unsafe")
        pred_0[st:en] = (y_mean + zb @ w0) + tw * tree0.predict(zb_f32)

        za: np.ndarray | None = None
        if p_adm > 0:
            assert sa_buf is not None and za_buf is not None and fa_buf is not None and sa_full_buf is not None
            assert z1_f32_buf is not None and w1_b is not None and w1_a is not None and tree1 is not None
            za = za_buf[:m]
            _fill_std_chunk(
                cand_X, c_idx, med_a, sd_a, sa_buf[:m], za, fa_buf[:m],
                col_indices=adm_list, s_full_buf=sa_full_buf[:m],
            )
            z1_f32 = z1_f32_buf[:m]
            z1_f32[:, :p_base] = zb_f32
            np.copyto(z1_f32[:, p_base:], za, casting="unsafe")
            pred_1[st:en] = (y_mean + zb @ w1_b + za @ w1_a) + tw * tree1.predict(z1_f32)

        if need_h0 or need_h1:
            assert hz_b_buf is not None
            hz_b = hz_b_buf[:m]
            for out_j, src_j in enumerate(haz_b_list):
                hz_b[:, out_j] = zb[:, src_j]
            if need_hx:
                assert sh_buf is not None and zh_buf is not None and fh_buf is not None
                zh = zh_buf[:m]
                _fill_std_chunk(haz_extra_X, c_idx, med_hx, sd_hx, sh_buf[:m], zh, fh_buf[:m])
                hz_b[:, p_hb:] = zh
            if clf_0b is not None and iso_0b is not None:
                p0_b[st:en] = np.clip(iso_0b.predict(clf_0b.predict_proba(hz_b)[:, 1]), 0.0, 1.0)
            if clf_0s is not None and iso_0s is not None:
                p0_s[st:en] = np.clip(iso_0s.predict(clf_0s.predict_proba(hz_b)[:, 1]), 0.0, 1.0)
            if need_h1:
                assert hz_1_buf is not None and za is not None
                hz_1 = hz_1_buf[:m]
                hz_1[:, :p_hb + p_hx] = hz_b
                hz_1[:, p_hb + p_hx:] = za
                if clf_1b is not None and iso_1b is not None:
                    p1_b[st:en] = np.clip(iso_1b.predict(clf_1b.predict_proba(hz_1)[:, 1]), 0.0, 1.0)
                if clf_1s is not None and iso_1s is not None:
                    p1_s[st:en] = np.clip(iso_1s.predict(clf_1s.predict_proba(hz_1)[:, 1]), 0.0, 1.0)

    if p_adm == 0:
        pred_1 = pred_0.copy()
    if timings is not None:
        timings["hazard"] = timings.get("hazard", 0.0) + (time.monotonic() - _t3)

    return pred_0, pred_1, p0_b, p0_s, p1_b, p1_s, lb, ls


def _fit_predict_ridge_plus_tree(
    X_train: np.ndarray,
    y_train: np.ndarray,
    X_pred: np.ndarray,
    *,
    ridge_alpha: float = 100.0,
    tree_weight: float = 0.40,
    max_tree_train_rows: int = 350_000,
) -> np.ndarray:
    """严格训练折内标准化 + Ridge 线性主干 + 正则化浅树残差（参考口，供单测等价性对拍）。"""
    n_tr, p = X_train.shape
    if n_tr < 50 or p == 0:
        return np.zeros(len(X_pred), dtype=np.float64)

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
    """L2 Logistic + Isotonic PAVA 涨跌停锁死概率及事前条件尾部损失模型（参考口，供单测等价性对拍）。"""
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


_SIGN_MASK_U64 = np.uint64(0x8000000000000000)
_ALL_ONES_U64 = np.uint64(0xFFFFFFFFFFFFFFFF)


def _float64_to_sortable_uint64(x: np.ndarray) -> np.ndarray:
    """将有限 float64 双射保序映射到 uint64（先将 -0.0 规范化为 +0.0）。"""
    xc = np.ascontiguousarray(x + 0.0, dtype=np.float64)
    u = xc.view(np.uint64)
    mask = np.where((u & _SIGN_MASK_U64) != 0, _ALL_ONES_U64, _SIGN_MASK_U64)
    return u ^ mask


def _sortable_uint64_to_float64(s: np.ndarray) -> np.ndarray:
    sc = np.ascontiguousarray(s, dtype=np.uint64)
    mask = np.where((sc & _SIGN_MASK_U64) != 0, _SIGN_MASK_U64, _ALL_ONES_U64)
    return (sc ^ mask).view(np.float64)


def _make_sorted_block(hs: np.ndarray, hy: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    order = np.argsort(hs, kind="mergesort")
    sx = np.ascontiguousarray(hs[order] + 0.0, dtype=np.float64)
    sy = np.ascontiguousarray(hy[order], dtype=np.float64)
    cs_x = np.empty(len(sx) + 1, dtype=np.float64)
    cs_x[0] = 0.0
    np.cumsum(sx, out=cs_x[1:])
    cs_y = np.empty(len(sy) + 1, dtype=np.float64)
    cs_y[0] = 0.0
    np.cumsum(sy, out=cs_y[1:])
    return sx, cs_x, cs_y


def _exact_quantiles_from_sorted_blocks(
    blocks: Sequence[tuple[np.ndarray, np.ndarray, np.ndarray]],
    qs: np.ndarray,
    total_n: int,
) -> np.ndarray:
    """在 M 个已排序数组块上经 IEEE-754 保序 uint64 并行二分求精确分位点（与 np.quantile 0-ULP 等价）。"""
    v_idx = qs * float(total_n - 1)
    lo_k = np.floor(v_idx).astype(np.int64)
    hi_k = np.ceil(v_idx).astype(np.int64)
    frac = v_idx - lo_k

    needed_ks, inv_all = np.unique(np.concatenate([lo_k, hi_k]), return_inverse=True)
    n_k = len(needed_ks)
    min_f = min(float(b[0][0]) for b in blocks)
    max_f = max(float(b[0][-1]) for b in blocks)
    if min_f == max_f:
        vals = np.full(n_k, min_f, dtype=np.float64)
    else:
        min_u = _float64_to_sortable_uint64(np.array([min_f], dtype=np.float64))[0]
        max_u = _float64_to_sortable_uint64(np.array([max_f], dtype=np.float64))[0]
        lo_u = np.full(n_k, min_u, dtype=np.uint64)
        hi_u = np.full(n_k, max_u, dtype=np.uint64)
        for _ in range(64):
            active = lo_u < hi_u
            if not np.any(active):
                break
            act_idx = np.flatnonzero(active)
            mid_u = lo_u[act_idx] + ((hi_u[act_idx] - lo_u[act_idx]) >> np.uint64(1))
            mid_f = _sortable_uint64_to_float64(mid_u)
            cnt = np.zeros(len(act_idx), dtype=np.int64)
            for bx, _, _ in blocks:
                cnt += np.searchsorted(bx, mid_f, side="right")
            go_left = cnt > needed_ks[act_idx]
            hi_u[act_idx[go_left]] = mid_u[go_left]
            lo_u[act_idx[~go_left]] = mid_u[~go_left] + np.uint64(1)
        vals = _sortable_uint64_to_float64(lo_u) + 0.0

    m = len(qs)
    v_lo = vals[inv_all[:m]]
    v_hi = vals[inv_all[m:]]
    return np.where(lo_k == hi_k, v_lo, v_lo + frac * (v_hi - v_lo))


def _online_pava_calibrate_stream_reference(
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
    """分 grid / wakeup 体制独立在线因果 PAVA 校准参考口（供单测等价性对拍基准）。"""
    out = np.zeros(len(day_idx), dtype=np.float64)
    for regime_grid in (True, False):
        r_mask = (is_grid == regime_grid) & np.isfinite(raw_score)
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
    """分 grid / wakeup 体制独立在线因果 PAVA 校准（按有效成熟日排序 + 分块有序前缀和，与参考口逐位等价 atol <= 1e-12）。"""
    out = np.zeros(len(day_idx), dtype=np.float64)
    qs = np.linspace(0.0, 1.0, n_bins + 1)
    super_block_rows = 1_000_000
    max_tail_blocks = 14

    for regime_grid in (True, False):
        r_mask = (is_grid == regime_grid) & np.isfinite(raw_score)
        r_idx = np.flatnonzero(r_mask)
        if len(r_idx) == 0:
            continue
        oof_r_idx = np.flatnonzero(r_mask & oof_mask)
        if len(oof_r_idx) == 0:
            continue

        # 一次性按 day_idx 稳定分桶 OOF 当日索引
        ord_oof = np.argsort(day_idx[oof_r_idx], kind="mergesort")
        oof_sorted_idx = oof_r_idx[ord_oof]
        oof_sorted_days = day_idx[oof_sorted_idx]
        u_oof_days, u_starts = np.unique(oof_sorted_days, return_index=True)
        u_ends = np.append(u_starts[1:], len(oof_sorted_idx))

        # (day_idx < d_cur) & (maturity_day_idx < d_cur) 等价于 max(day_idx, maturity_day_idx) < d_cur
        eff_mat = np.maximum(day_idx[r_idx].astype(np.int32), maturity_day_idx[r_idx].astype(np.int32))
        ord_m = np.argsort(eff_mat, kind="mergesort")
        eff_sorted = eff_mat[ord_m]
        r_sorted = r_idx[ord_m]
        hs_all = raw_score[r_sorted]
        hy_all = y_std[r_sorted]

        super_blocks: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []
        tail_blocks: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []
        tail_rows = 0
        tail_start_pos = 0
        prev_hist_end = 0

        for k_d, d_cur_i in enumerate(u_oof_days.tolist()):
            cur_idx = oof_sorted_idx[int(u_starts[k_d]):int(u_ends[k_d])]
            if len(cur_idx) == 0:
                continue
            hist_end = int(np.searchsorted(eff_sorted, d_cur_i, side="left"))
            if hist_end > prev_hist_end:
                new_n = hist_end - prev_hist_end
                if new_n >= super_block_rows:
                    # 一次性跨入大块（如首日 OOF 前的全部预热期），连同当前尾部压实为一个超块
                    super_blocks.append(_make_sorted_block(hs_all[tail_start_pos:hist_end], hy_all[tail_start_pos:hist_end]))
                    tail_blocks.clear()
                    tail_rows = 0
                    tail_start_pos = hist_end
                else:
                    tail_blocks.append(_make_sorted_block(hs_all[prev_hist_end:hist_end], hy_all[prev_hist_end:hist_end]))
                    tail_rows += new_n
                    if tail_rows >= super_block_rows or len(tail_blocks) >= max_tail_blocks:
                        super_blocks.append(_make_sorted_block(hs_all[tail_start_pos:hist_end], hy_all[tail_start_pos:hist_end]))
                        tail_blocks.clear()
                        tail_rows = 0
                        tail_start_pos = hist_end
                prev_hist_end = hist_end

            if hist_end < min_history:
                out[cur_idx] = raw_score[cur_idx]
                continue

            active_blocks = super_blocks + tail_blocks
            q_vals = _exact_quantiles_from_sorted_blocks(active_blocks, qs, hist_end)
            edges = np.unique(q_vals)
            if len(edges) < 3:
                y_tot = sum(float(b[2][-1]) for b in active_blocks)
                out[cur_idx] = y_tot / float(hist_end)
                continue

            inner_edges = edges[1:-1]
            n_b = len(edges) - 1
            b_cnt = np.zeros(n_b, dtype=np.float64)
            b_sum = np.zeros(n_b, dtype=np.float64)
            b_xsum = np.zeros(n_b, dtype=np.float64)
            for bx, cs_x, cs_y in active_blocks:
                # 严格对偶：参考口 searchsorted(inner_edges, x, side="right") 令 x < e_k 落入左侧分箱、x >= e_k 落入右侧分箱，对应 bx 上 side="left"！
                cuts = np.searchsorted(bx, inner_edges, side="left")
                # 0, cuts..., len(bx) 对应各分箱边界在有序块内的精确切片
                n_blk = len(bx)
                if len(cuts) == 1:
                    c0 = int(cuts[0])
                    b_cnt[0] += c0
                    b_cnt[1] += n_blk - c0
                    b_xsum[0] += cs_x[c0]
                    b_xsum[1] += cs_x[n_blk] - cs_x[c0]
                    b_sum[0] += cs_y[c0]
                    b_sum[1] += cs_y[n_blk] - cs_y[c0]
                else:
                    bounds = np.empty(n_b + 1, dtype=np.int64)
                    bounds[0] = 0
                    bounds[1:-1] = cuts
                    bounds[-1] = n_blk
                    b_cnt += np.diff(bounds)
                    b_xsum += np.diff(cs_x[bounds])
                    b_sum += np.diff(cs_y[bounds])

            nz = b_cnt > 0
            if int(nz.sum()) < 2:
                y_tot = sum(float(b[2][-1]) for b in active_blocks)
                out[cur_idx] = y_tot / float(hist_end)
                continue

            bx_fit = b_xsum[nz] / b_cnt[nz]
            by_fit = b_sum[nz] / b_cnt[nz]
            bw_fit = b_cnt[nz]
            iso = IsotonicRegression(out_of_bounds="clip")
            iso.fit(bx_fit, by_fit, sample_weight=bw_fit)
            out[cur_idx] = iso.predict(raw_score[cur_idx])
    return out


def _monthly_fold_pava_calibrate_stream_reference(
    *,
    day_idx: np.ndarray,
    row_ym_id: np.ndarray,
    month_first_day_pairs: Sequence[tuple[int, int]],
    maturity_day_idx: np.ndarray,
    is_grid: np.ndarray,
    raw_score: np.ndarray,
    y_std: np.ndarray,
    oof_mask: np.ndarray,
    n_bins: int = 80,
    min_history: int = 200,
) -> np.ndarray:
    """按 15 个月度 OOF 折分 grid/wakeup 体制独立因果 PAVA 校准参考口（供单测等价性对拍）。"""
    out = np.zeros(len(day_idx), dtype=np.float64)
    qs = np.linspace(0.0, 1.0, n_bins + 1)

    for regime_grid in (True, False):
        r_mask = (is_grid == regime_grid) & oof_mask & np.isfinite(raw_score)
        r_idx = np.flatnonzero(r_mask)
        if len(r_idx) == 0:
            continue

        eff_mat = np.maximum(day_idx[r_idx].astype(np.int32), maturity_day_idx[r_idx].astype(np.int32))
        ord_m = np.argsort(eff_mat, kind="mergesort")
        eff_sorted = eff_mat[ord_m]
        r_sorted = r_idx[ord_m]
        hs_sorted = raw_score[r_sorted]
        hy_sorted = y_std[r_sorted]

        r_ym = row_ym_id[r_idx]
        for ym_id, fd in month_first_day_pairs:
            cur_idx = r_idx[r_ym == ym_id]
            if len(cur_idx) == 0:
                continue
            hist_end = int(np.searchsorted(eff_sorted, int(fd), side="left"))
            if hist_end < min_history:
                out[cur_idx] = raw_score[cur_idx]
                continue
            hs = hs_sorted[:hist_end]
            hy = hy_sorted[:hist_end]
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
            iso = IsotonicRegression(out_of_bounds="clip")
            iso.fit(b_xsum[nz] / b_cnt[nz], b_sum[nz] / b_cnt[nz], sample_weight=b_cnt[nz])
            out[cur_idx] = iso.predict(raw_score[cur_idx])
    return out


def _monthly_fold_pava_calibrate_stream(
    *,
    day_idx: np.ndarray,
    row_ym_id: np.ndarray,
    month_first_day_pairs: Sequence[tuple[int, int]],
    maturity_day_idx: np.ndarray,
    is_grid: np.ndarray,
    raw_score: np.ndarray,
    y_std: np.ndarray,
    oof_mask: np.ndarray,
    n_bins: int = 80,
    min_history: int = 200,
) -> np.ndarray:
    """主控批准的按 15 个月度 OOF 折分 grid/wakeup 体制独立因果 PAVA 校准（单遍按月分块排序 + 精确前缀和差分，与参考口 atol<=1e-11 逐位等价）：
    - 仅使用 < first_day_k 且 maturity_day_idx < first_day_k 的真实折外历史预测（排除预热期零占位行，零跨折 F5 泄漏、零月内漂移）；
    - 首月历史不足 min_history 时原样透传 raw_score，80 分箱加权 IsotonicRegression 与轨道 C 对齐，耗时 < 2s。
    """
    out = np.zeros(len(day_idx), dtype=np.float64)
    if not month_first_day_pairs:
        return out
    qs = np.linspace(0.0, 1.0, n_bins + 1)
    ordered_pairs = sorted(((int(ym_id), int(fd)) for ym_id, fd in month_first_day_pairs), key=lambda x: x[1])
    unique_fds = np.unique(np.array([fd for _, fd in ordered_pairs], dtype=np.int32))
    n_buckets = len(unique_fds)

    def _run_regime(regime_grid: bool) -> None:
        r_mask = (is_grid == regime_grid) & oof_mask & np.isfinite(raw_score)
        r_idx = np.flatnonzero(r_mask)
        if len(r_idx) == 0:
            return

        eff_mat = np.maximum(day_idx[r_idx].astype(np.int32), maturity_day_idx[r_idx].astype(np.int32))
        b_ids = np.searchsorted(unique_fds, eff_mat, side="right")
        rs_r = raw_score[r_idx]
        ys_r = y_std[r_idx]

        # 按 <=14 个月桶各自一次排序并构建前缀和，消除 14 折重复 O(N log N) 全量 quantile 排序
        blocks: list[tuple[np.ndarray, np.ndarray, np.ndarray] | None] = [None] * n_buckets
        for b_k in range(n_buckets):
            loc = np.flatnonzero(b_ids == b_k)
            if len(loc) > 0:
                blocks[b_k] = _make_sorted_block(rs_r[loc], ys_r[loc])

        r_ym = row_ym_id[r_idx]
        for ym_id, fd in ordered_pairs:
            cur_idx = r_idx[r_ym == ym_id]
            if len(cur_idx) == 0:
                continue
            pos = int(np.searchsorted(unique_fds, fd, side="left"))
            active_blocks = [b for b in blocks[:pos + 1] if b is not None]
            total_n = sum(len(b[0]) for b in active_blocks)
            if total_n < min_history:
                out[cur_idx] = raw_score[cur_idx]
                continue
            edges = np.unique(_exact_quantiles_from_sorted_blocks(active_blocks, qs, total_n))
            if len(edges) < 3:
                out[cur_idx] = sum(float(b[2][-1]) for b in active_blocks) / float(total_n)
                continue
            inner = edges[1:-1]
            n_b = len(edges) - 1
            b_cnt = np.zeros(n_b, dtype=np.float64)
            b_xsum = np.zeros(n_b, dtype=np.float64)
            b_sum = np.zeros(n_b, dtype=np.float64)
            bounds = np.empty(n_b + 1, dtype=np.int64)
            bounds[0] = 0
            for sx_b, cs_x_b, cs_y_b in active_blocks:
                # 严格对偶：bin_id = searchsorted(inner, x, side='right') <=> 切分位为 searchsorted(sx_b, inner, side='left')
                bounds[1:-1] = np.searchsorted(sx_b, inner, side="left")
                bounds[-1] = len(sx_b)
                b_cnt += np.diff(bounds)
                b_xsum += np.diff(cs_x_b[bounds])
                b_sum += np.diff(cs_y_b[bounds])
            nz = b_cnt > 0
            if int(nz.sum()) < 2:
                out[cur_idx] = sum(float(b[2][-1]) for b in active_blocks) / float(total_n)
                continue
            iso = IsotonicRegression(out_of_bounds="clip")
            iso.fit(b_xsum[nz] / b_cnt[nz], b_sum[nz] / b_cnt[nz], sample_weight=b_cnt[nz])
            out[cur_idx] = iso.predict(raw_score[cur_idx])

    if len(day_idx) >= 50_000:
        with ThreadPoolExecutor(max_workers=2) as p_pool:
            list(p_pool.map(_run_regime, (True, False)))
    else:
        _run_regime(True)
        _run_regime(False)
    return out


def _evaluate_orthogonal_factor_batch_fast(
    *,
    day_idx: np.ndarray,
    slot_id: np.ndarray,
    days: Sequence[str],
    feature_available_at_ns: np.ndarray,
    decision_at_ns: np.ndarray,
    candidate_factors: Mapping[str, np.ndarray],
    clean_residual_bp_by_horizon: Mapping[str, np.ndarray],
    arrival_half_spread_bp: np.ndarray,
    prior_liquidity_rmb: np.ndarray,
    base_factors: np.ndarray | None,
    f5_lock_flags: np.ndarray | None,
    oof_dates: Sequence[str],
    min_coverage_rate: float = 0.05,
) -> dict[str, Any]:
    """与冻结 factor_factory.evaluate_orthogonal_factor_batch 逐位等价的高速实现 (atol <= 1e-12)：
    - O(N log N) 一次稳定排序建截面（消除 O(D*S*N) 字符串全数组扫描）；
    - 每截面按唯一有限掩码缓存 SVD 正交基 Q（rcond=1e-8）并在全部 6 期限间复用 f_orth / rankdata / argsort；
    - 全部统计检验与格式校验直接调用冻结 eval_kernel / factor_factory 算子。
    """
    if not candidate_factors:
        raise ValueError("candidate_factors 不能为空")
    if not clean_residual_bp_by_horizon:
        raise ValueError("clean_residual_bp_by_horizon 至少需提供一个预测期限")

    n = len(day_idx)
    if n == 0:
        raise ValueError("样本行数不能为空")
    checked_oof = tuple(_dev_date_guard(str(d)) for d in oof_dates)
    if len(checked_oof) < 2 or list(checked_oof) != sorted(set(checked_oof)):
        raise ValueError("oof_dates 必须为至少 2 个严格递增且无重复的 OOF 交易日")
    oof_to_pos = {d: i for i, d in enumerate(checked_oof)}
    day_to_oof_pos = np.full(len(days), -1, dtype=np.int32)
    for di, ds in enumerate(days):
        if ds < OOF:
            continue
        if ds in oof_to_pos:
            day_to_oof_pos[di] = oof_to_pos[ds]
    row_oof_pos = day_to_oof_pos[day_idx]
    if np.any(row_oof_pos < 0):
        raise ValueError("因子正式折外筛选序列不得混入 < 2024-07-01 或不在 oof_dates 中的样本")

    t_feat = _as_int64_timestamps(feature_available_at_ns, "feature_available_at_ns")
    t_dec = _as_int64_timestamps(decision_at_ns, "decision_at_ns")
    t_feat_b, t_dec_b = np.broadcast_arrays(t_feat, t_dec)
    if len(t_feat_b) != n:
        raise ValueError("时戳数组长度与样本行数不一致")
    bad = np.flatnonzero(t_feat_b > t_dec_b)
    if len(bad):
        i = int(bad[0])
        raise CausalLeakageError(
            f"新因子可用时戳越过决策时点 (row={i}: {int(t_feat_b[i])} > {int(t_dec_b[i])})"
        )

    half_sp = np.asarray(arrival_half_spread_bp, dtype=np.float64)
    liq = np.asarray(prior_liquidity_rmb, dtype=np.float64)
    y_names = list(clean_residual_bp_by_horizon.keys())
    y_vecs = [np.asarray(clean_residual_bp_by_horizon[h], dtype=np.float64) for h in y_names]
    for h, y in zip(y_names, y_vecs):
        if y.shape != (n,) or not np.isfinite(y).all():
            raise ValueError(f"期限 {h!r} 的纯净残差标签长度不符或含 NaN/Inf")
    n_h = len(y_names)

    base_mat: np.ndarray | None = None
    if base_factors is not None:
        b_raw = np.asarray(base_factors, dtype=np.float64)
        base_mat = b_raw[:, None] if b_raw.ndim == 1 else b_raw
        if base_mat.shape[0] != n:
            raise ValueError("base_factors 行数与样本行数不一致")
    lock_arr = None if f5_lock_flags is None else np.asarray(f5_lock_flags, dtype=bool)
    n_days = len(checked_oof)

    cand_names = [str(k) for k in candidate_factors.keys()]
    cand_arrays: list[np.ndarray] = []
    cand_covs: list[float] = []
    for f_name in cand_names:
        f_arr = np.asarray(candidate_factors[f_name], dtype=np.float64)
        if f_arr.shape != (n,):
            raise ValueError(f"候选因子 {f_name!r} 长度 {f_arr.shape} != {(n,)}")
        cov = float(np.mean(np.isfinite(f_arr)))
        if cov < min_coverage_rate:
            raise ValueError(
                f"候选因子 {f_name!r} 有效覆盖率 {cov:.3f} < 最低门禁 {min_coverage_rate:.3f}（禁止静默零填充）"
            )
        cand_arrays.append(f_arr)
        cand_covs.append(cov)
    n_c = len(cand_names)

    # 一次性稳定按 (row_oof_pos, slot_id) 分桶截面
    max_slot = int(slot_id.max()) + 1 if n > 0 else 1
    sec_keys = row_oof_pos.astype(np.int64) * max_slot + slot_id.astype(np.int64)
    order = np.argsort(sec_keys, kind="mergesort")
    k_sorted = sec_keys[order]
    change = np.flatnonzero(np.diff(k_sorted) != 0) + 1
    starts = np.concatenate(([0], change))
    ends = np.concatenate((change, [n]))

    day_raw_ic = np.zeros((n_c, n_h, n_days), dtype=np.float64)
    day_orth_ic = np.zeros((n_c, n_h, n_days), dtype=np.float64)
    day_waist_orth_ic = np.zeros((n_c, n_h, n_days), dtype=np.float64)
    day_buy_top10 = np.zeros((n_c, n_h, n_days), dtype=np.float64)
    day_sell_top10 = np.zeros((n_c, n_h, n_days), dtype=np.float64)
    day_top_half_sp = np.zeros((n_c, n_h, n_days), dtype=np.float64)
    day_sec_cnt = np.zeros((n_c, n_h, n_days), dtype=np.int64)
    lock_aucs: list[list[float]] = [[] for _ in range(n_c)]
    lock_lifts: list[list[float]] = [[] for _ in range(n_c)]

    def _svd_projector(b_sub: np.ndarray | None, n_sub: int) -> np.ndarray | None:
        if b_sub is None or b_sub.size == 0:
            return None
        valid_cols = []
        for j_b in range(b_sub.shape[1]):
            col = b_sub[:, j_b]
            fin_b = np.isfinite(col)
            if fin_b.all():
                col_c = col
            elif fin_b.any():
                col_c = np.where(fin_b, col, float(np.median(col[fin_b])))
            else:
                col_c = np.zeros(n_sub, dtype=np.float64)
            std_b = float(np.std(col_c))
            if std_b > 1e-10:
                valid_cols.append((col_c - float(np.mean(col_c))) / std_b)
        if not valid_cols:
            return None
        design = np.column_stack([np.ones(n_sub, dtype=np.float64), *valid_cols])
        if n_sub <= design.shape[1] + 2:
            return None
        u_mat, s_vals, _ = np.linalg.svd(design, full_matrices=False)
        keep = s_vals > (1e-8 * float(s_vals[0]))
        return u_mat[:, keep]

    def _rank_z(arr: np.ndarray) -> tuple[np.ndarray, float] | None:
        if len(arr) < 5:
            return None
        r = rankdata(arr, method="average")
        rc = r - float(np.mean(r))
        rn = float(np.linalg.norm(rc))
        if rn <= 1e-12 * math.sqrt(len(arr)):
            return None
        return rc, rn

    def _eval_sec_range(sec_pairs: Sequence[tuple[int, int]]) -> tuple[list[list[float]], list[list[float]]]:
        local_aucs: list[list[float]] = [[] for _ in range(n_c)]
        local_lifts: list[list[float]] = [[] for _ in range(n_c)]
        for st, en in sec_pairs:
            idx = order[st:en]
            n_sec = len(idx)
            d_pos = int(k_sorted[st]) // max_slot
            if n_sec >= 10:
                liq_sec = liq[idx]
                pct = (rankdata(np.where(np.isfinite(liq_sec), liq_sec, 0.0), method="average") - 0.5) / n_sec
                w_local = (pct >= 0.10) & (pct < 0.90)
            else:
                w_local = np.ones(n_sec, dtype=bool)

            sp_sec = half_sp[idx]
            b_sec = None if base_mat is None else base_mat[idx]
            y_secs = [yv[idx] for yv in y_vecs]
            l_sec = None if lock_arr is None else lock_arr[idx]

            # 单截面内按有限掩码缓存 SVD 正交投影基与全部期限 y 秩向量
            q_cache: dict[bytes, np.ndarray | None] = {}
            ry_full_cache: dict[bytes, list[tuple[np.ndarray, float] | None]] = {}
            ry_waist_cache: dict[bytes, list[tuple[np.ndarray, float] | None]] = {}

            for ci in range(n_c):
                f_sec = cand_arrays[ci][idx]
                valid = np.isfinite(f_sec)
                n_val = int(valid.sum())
                if n_val < 10:
                    continue
                all_v = n_val == n_sec
                f_sub = f_sec if all_v else f_sec[valid]

                # 锁死排雷统计（按 factor_factory.py 第 329-340 行口径，不受 std(f_sub) 过滤前的分支外影响）
                if l_sec is not None:
                    l_sub = l_sec if all_v else l_sec[valid]
                    base_rate = float(np.mean(l_sub))
                    if 0.0 < base_rate < 1.0:
                        auc_v = _binary_auc_1d(f_sub, l_sub)
                        if math.isfinite(auc_v):
                            local_aucs[ci].append(auc_v)
                        k_t = max(1, n_val // 10)
                        top_l = np.argsort(f_sub)[-k_t:]
                        local_lifts[ci].append(float(np.mean(l_sub[top_l])) / base_rate)

                if float(np.std(f_sub)) <= 1e-12:
                    continue

                mask_key = b"ALL" if all_v else valid.tobytes()
                if mask_key not in q_cache:
                    b_sub = b_sec if (b_sec is None or all_v) else b_sec[valid]
                    q_cache[mask_key] = _svd_projector(b_sub, n_val)
                q_proj = q_cache[mask_key]

                f_clean = f_sub - float(np.mean(f_sub))
                f_orth = f_clean if q_proj is None else (f_clean - q_proj @ (q_proj.T @ f_clean))

                rf_raw = _rank_z(f_sub)
                rf_orth = _rank_z(f_orth)

                w_valid = w_local if all_v else w_local[valid]
                n_wv = int(w_valid.sum())
                rf_waist = _rank_z(f_orth[w_valid]) if n_wv >= 8 else None

                k_tail = max(1, n_val // 10)
                ord_orth = np.argsort(f_orth)
                top_hi = ord_orth[-k_tail:]
                top_lo = ord_orth[:k_tail]
                sp_sub = sp_sec if all_v else sp_sec[valid]
                sp_tail = float(0.5 * (np.mean(sp_sub[top_hi]) + np.mean(sp_sub[top_lo])))

                if mask_key not in ry_full_cache:
                    ry_f_list: list[tuple[np.ndarray, float] | None] = []
                    ry_w_list: list[tuple[np.ndarray, float] | None] = []
                    for hi in range(n_h):
                        ys = y_secs[hi] if all_v else y_secs[hi][valid]
                        ry_f_list.append(_rank_z(ys))
                        ry_w_list.append(_rank_z(ys[w_valid]) if n_wv >= 8 else None)
                    ry_full_cache[mask_key] = ry_f_list
                    ry_waist_cache[mask_key] = ry_w_list

                ry_f_list = ry_full_cache[mask_key]
                ry_w_list = ry_waist_cache[mask_key]

                for hi in range(n_h):
                    ry_f = ry_f_list[hi]
                    ric = 0.0 if (rf_raw is None or ry_f is None) else float(np.dot(rf_raw[0], ry_f[0]) / (rf_raw[1] * ry_f[1]))
                    oic = 0.0 if (rf_orth is None or ry_f is None) else float(np.dot(rf_orth[0], ry_f[0]) / (rf_orth[1] * ry_f[1]))
                    if not (math.isfinite(ric) and math.isfinite(oic)):
                        continue
                    if n_wv >= 8:
                        ry_w = ry_w_list[hi]
                        wic = 0.0 if (rf_waist is None or ry_w is None) else float(np.dot(rf_waist[0], ry_w[0]) / (rf_waist[1] * ry_w[1]))
                    else:
                        wic = oic

                    ys = y_secs[hi] if all_v else y_secs[hi][valid]
                    day_raw_ic[ci, hi, d_pos] += ric
                    day_orth_ic[ci, hi, d_pos] += oic
                    day_waist_orth_ic[ci, hi, d_pos] += wic if math.isfinite(wic) else 0.0
                    day_buy_top10[ci, hi, d_pos] += float(np.mean(ys[top_hi]))
                    day_sell_top10[ci, hi, d_pos] += float(-np.mean(ys[top_lo]))
                    day_top_half_sp[ci, hi, d_pos] += sp_tail
                    day_sec_cnt[ci, hi, d_pos] += 1
        return local_aucs, local_lifts

    # 按互不相交的连续 d_pos 切分截面批次，多线程并行且保持逐日累加顺序与锁死列表时序 100% 逐位一致
    sec_by_day: list[list[tuple[int, int]]] = [[] for _ in range(n_days)]
    for st_i, en_i in zip(starts.tolist(), ends.tolist()):
        sec_by_day[int(k_sorted[st_i]) // max_slot].append((st_i, en_i))

    n_fb_workers = min(12, n_days) if (n >= 50_000 and n_days >= 12) else 1
    if n_fb_workers == 1:
        all_sec_pairs = [p for day_secs in sec_by_day for p in day_secs]
        w_res = [_eval_sec_range(all_sec_pairs)]
    else:
        day_step = (n_days + n_fb_workers - 1) // n_fb_workers
        worker_batches: list[list[tuple[int, int]]] = []
        for d_lo in range(0, n_days, day_step):
            batch_pairs = [p for ds in sec_by_day[d_lo:min(n_days, d_lo + day_step)] for p in ds]
            if batch_pairs:
                worker_batches.append(batch_pairs)
        with ThreadPoolExecutor(max_workers=len(worker_batches)) as fb_pool:
            w_res = list(fb_pool.map(_eval_sec_range, worker_batches))

    for local_aucs, local_lifts in w_res:
        for ci in range(n_c):
            if local_aucs[ci]:
                lock_aucs[ci].extend(local_aucs[ci])
            if local_lifts[ci]:
                lock_lifts[ci].extend(local_lifts[ci])

    raw_evals: list[OrthogonalFactorEval] = []
    peak_p_values: list[float] = []
    zeros_d = np.zeros(n_days, dtype=np.float64)

    for ci, f_name in enumerate(cand_names):
        by_h_out: dict[str, dict[str, Any]] = {}
        orth_t_map: dict[str, float] = {}
        best_p = 1.0
        for hi, h_name in enumerate(y_names):
            cnt_h = day_sec_cnt[ci, hi]
            act = cnt_h > 0
            raw_series = np.divide(day_raw_ic[ci, hi], cnt_h, out=np.zeros(n_days), where=act)
            orth_series = np.divide(day_orth_ic[ci, hi], cnt_h, out=np.zeros(n_days), where=act)
            waist_series = np.divide(day_waist_orth_ic[ci, hi], cnt_h, out=np.zeros(n_days), where=act)
            buy_series = np.divide(day_buy_top10[ci, hi], cnt_h, out=np.zeros(n_days), where=act)
            sell_series = np.divide(day_sell_top10[ci, hi], cnt_h, out=np.zeros(n_days), where=act)
            sp_mean = float(np.mean(day_top_half_sp[ci, hi, act] / cnt_h[act])) if act.any() else 0.0

            orth_hac = paired_daily_hac(checked_oof, zeros_d, orth_series)
            waist_hac = paired_daily_hac(checked_oof, zeros_d, waist_series)
            raw_hac = paired_daily_hac(checked_oof, zeros_d, raw_series)

            sign = 1.0 if orth_hac["mean_delta_bp"] >= 0.0 else -1.0
            dir_buy_mean = float(np.mean(buy_series[act])) if sign >= 0 else float(-np.mean(sell_series[act]))
            dir_sell_mean = float(np.mean(sell_series[act])) if sign >= 0 else float(-np.mean(buy_series[act]))

            t_val = 0.0 if orth_hac["t_stat"] is None else float(orth_hac["t_stat"])
            p_val = 1.0 if orth_hac["p_value_two_sided"] is None else float(orth_hac["p_value_two_sided"])
            orth_t_map[h_name] = t_val
            best_p = min(best_p, p_val)

            by_h_out[h_name] = {
                "raw_rank_ic_mean": float(raw_hac["mean_delta_bp"]),
                "raw_rank_ic_t": raw_hac["t_stat"],
                "orth_rank_ic_mean": float(orth_hac["mean_delta_bp"]),
                "orth_rank_ic_t": orth_hac["t_stat"],
                "orth_rank_ic_p": p_val,
                "waist_80pct_orth_ic_mean": float(waist_hac["mean_delta_bp"]),
                "waist_80pct_orth_ic_t": waist_hac["t_stat"],
                "top10pct_buy_gross_bp": dir_buy_mean,
                "top10pct_sell_gross_bp": dir_sell_mean,
                "arrival_half_spread_bp": sp_mean,
                "buy_besm": (dir_buy_mean / sp_mean) if sp_mean > 0 else None,
                "sell_besm": (dir_sell_mean / sp_mean) if sp_mean > 0 else None,
                "buy_daily_hac": summarize_daily_series(checked_oof, buy_series if sign >= 0 else -sell_series),
                "sell_daily_hac": summarize_daily_series(checked_oof, sell_series if sign >= 0 else -buy_series),
            }

        auc_mean = float(np.mean(lock_aucs[ci])) if lock_aucs[ci] else None
        lift_mean = float(np.mean(lock_lifts[ci])) if lock_lifts[ci] else None
        speed_cls, peak_h, rec_anchor = classify_signal_half_life(orth_t_map)
        raw_evals.append(
            OrthogonalFactorEval(
                factor_name=f_name,
                coverage_rate=cand_covs[ci],
                natural_speed_class=speed_cls,
                peak_horizon=peak_h,
                recommended_anchor=rec_anchor,
                by_horizon=by_h_out,
                lock_hazard_auc_mean=auc_mean,
                lock_top_decile_lift=lift_mean,
            )
        )
        peak_p_values.append(best_p)

    q_vals = benjamini_hochberg_fdr(peak_p_values)
    final_evals = [
        OrthogonalFactorEval(
            factor_name=ev.factor_name,
            coverage_rate=ev.coverage_rate,
            natural_speed_class=ev.natural_speed_class,
            peak_horizon=ev.peak_horizon,
            recommended_anchor=ev.recommended_anchor,
            by_horizon=ev.by_horizon,
            lock_hazard_auc_mean=ev.lock_hazard_auc_mean,
            lock_top_decile_lift=ev.lock_top_decile_lift,
            fdr_q_value_peak=float(q_v),
        )
        for ev, q_v in zip(raw_evals, q_vals)
    ]
    admitted = [
        ev.factor_name
        for ev in final_evals
        if ev.fdr_q_value_peak is not None
        and ev.fdr_q_value_peak <= 0.05
        and abs(float(ev.by_horizon[ev.peak_horizon]["orth_rank_ic_t"] or 0.0)) >= 2.0
    ]
    report = {
        "schema": "t0fp.orthogonal_factor_batch.v1",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "max_date": max(checked_oof) if checked_oof else DEV_MAX_DATE,
        "oof_days": n_days,
        "n_candidates": len(final_evals),
        "admitted_orthogonal_factors": admitted,
        "factors": {ev.factor_name: ev.to_dict() for ev in final_evals},
    }
    assert_zero_security_codes(report)
    return report


def _eval_dual_anchor_jobs_parallel(
    jobs: Sequence[tuple[Sequence[SignalEvent], str]],
    *,
    oof_dates: Sequence[str],
    book_depth: BookDepthTable,
    allow_fork: bool = True,
    min_fork_events: int = 5_000,
) -> list[DualAnchorReport]:
    """在 POSIX (Linux) 且单主线程空闲时使用 CoW os.fork() 零拷贝并行评估多路冻结 evaluate_dual_anchor。
    Windows 或小样本自动退回进程内串行；严格逐字调用冻结 eval_kernel.evaluate_dual_anchor，结果 0-ULP 逐位等价。
    """
    n_jobs = len(jobs)
    if n_jobs == 0:
        return []
    total_events = sum(len(evs) for evs, _ in jobs)
    if (not allow_fork) or (not hasattr(os, "fork")) or n_jobs == 1 or total_events < min_fork_events:
        return [
            evaluate_dual_anchor(evs, oof_dates=oof_dates, book_depth=book_depth, position_mode=p_mode)
            for evs, p_mode in jobs
        ]

    sys.stdout.flush()
    sys.stderr.flush()
    children: list[tuple[int, int, int]] = []  # (job_idx, pid, read_fd)
    try:
        for j_idx, (evs, p_mode) in enumerate(jobs):
            r_fd, w_fd = os.pipe()
            pid = os.fork()
            if pid == 0:
                os.close(r_fd)
                for _, _, prev_r in children:
                    os.close(prev_r)
                try:
                    rep = evaluate_dual_anchor(
                        evs,
                        oof_dates=oof_dates,
                        book_depth=book_depth,
                        position_mode=p_mode,
                    )
                    payload = pickle.dumps(("ok", rep), protocol=pickle.HIGHEST_PROTOCOL)
                except BaseException as exc:  # pragma: no cover
                    payload = pickle.dumps(("err", f"{type(exc).__name__}: {exc}"), protocol=pickle.HIGHEST_PROTOCOL)
                view = memoryview(payload)
                written = 0
                while written < len(view):
                    written += os.write(w_fd, view[written:])
                os.close(w_fd)
                os._exit(0)
            else:
                os.close(w_fd)
                children.append((j_idx, pid, r_fd))

        bufs: dict[int, bytearray] = {j_idx: bytearray() for j_idx, _, _ in children}
        sel = selectors.DefaultSelector()
        for j_idx, _, r_fd in children:
            sel.register(r_fd, selectors.EVENT_READ, data=j_idx)

        try:
            while sel.get_map():
                for key, _ in sel.select():
                    r_fd = int(key.fileobj)
                    j_idx = int(key.data)
                    chunk = os.read(r_fd, 65_536)
                    if chunk:
                        bufs[j_idx].extend(chunk)
                    else:
                        sel.unregister(r_fd)
                        os.close(r_fd)
        finally:
            sel.close()
    finally:
        statuses: dict[int, int] = {}
        for j_idx, pid, _ in children:
            _, st = os.waitpid(pid, 0)
            statuses[j_idx] = st

    results: list[DualAnchorReport] = []
    for j_idx in range(n_jobs):
        st = statuses.get(j_idx, 1)
        if st != 0:
            raise RuntimeError(f"evaluate_dual_anchor 子进程 {j_idx} 异常退出 (status={st})")
        tag, obj = pickle.loads(bytes(bufs[j_idx]))
        if tag != "ok":
            raise RuntimeError(f"evaluate_dual_anchor 子进程 {j_idx} 报错: {obj}")
        results.append(obj)
    return results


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
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE, byte_reader=make_wenjie_s3_byte_reader(store))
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
    max_horizon_workers: int = 1,
    max_fold_workers: int = 8,
    horizons_subset: Sequence[str] | None = None,
    benchmark_only: bool = False,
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

    # 1. 流式分批零 SQL 读取 425 日封存 Phase 1 Panel v2 与 Phase 2 Cutoff L2（线程局部 S3 并发直读，即读即转紧凑数组）
    pa.set_cpu_count(2)
    pa.set_io_thread_count(2)
    tl_s3 = _ThreadLocalWenjieS3("wenjie")
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE, byte_reader=tl_s3.make_byte_reader())
    ref_by_dc, _, ind_list = _load_daily_ref_and_barra(store, days, "XSHE")
    ind_to_id = {ind: i for i, ind in enumerate(ind_list)}

    def _read_day_pair(d: str) -> tuple[str, pa.Table, pa.Table]:
        p1_raw = tl_s3.get(f"{XSHE_PANEL_S3_PREFIX}{d}.parquet")
        p2_raw = tl_s3.get(f"{XSHE_L2_S3_PREFIX}{d}.parquet")
        if p1_raw is None or p2_raw is None:
            raise FileNotFoundError(f"深市封存缺失 {d} Phase 1 或 Phase 2 分片")
        t1 = read_sealed_parquet_bytes(cat, p1_raw, day=d, source_label=f"xshe_p1_{d}")
        t2 = read_sealed_parquet_bytes(cat, p2_raw, day=d, source_label=f"xshe_p2_{d}")
        return d, t1, t2

    n_slots = len(DECISION_CUTOFFS_NS_V2)
    probe_set = set(PROBES)
    probe_p1: dict[str, pd.DataFrame] = {}
    probe_p2: dict[str, pd.DataFrame] = {}
    tmp_code_to_id: dict[str, int] = {}
    tmp_codes: list[str] = []

    def _intern_unique_codes(u_strs: Sequence[str]) -> np.ndarray:
        out_c = np.empty(len(u_strs), dtype=np.int32)
        for i_c, cs in enumerate(u_strs):
            cid = tmp_code_to_id.get(cs)
            if cid is None:
                cid = len(tmp_codes)
                tmp_code_to_id[cs] = cid
                tmp_codes.append(cs)
            out_c[i_c] = cid
        return out_c

    chunks: list[dict[str, np.ndarray]] = []
    day_grid_meta: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
    wakeup_l2_nan_violations = 0
    batch_days = 24
    with ThreadPoolExecutor(max_workers=8) as pool:
        for b_lo in range(0, n_days, batch_days):
            b_days = days[b_lo:min(n_days, b_lo + batch_days)]
            for offset_d, (d, t1, t2) in enumerate(pool.map(_read_day_pair, b_days)):
                t_d = b_lo + offset_d
                if d in probe_set and not benchmark_only:
                    probe_p1[d] = t1.to_pandas()
                    probe_p2[d] = t2.to_pandas()

                # 按当日唯一股票 (~2,850 只) 一次映射 code_id / industry / log_mcap，消除 7,200 万次 Python 字典查询！
                codes_1_raw = t1.column("code").to_numpy(zero_copy_only=False)
                u1_raw, inv1 = np.unique(codes_1_raw, return_inverse=True)
                u1_strs = [str(x) for x in u1_raw.tolist()]
                u1_cids = _intern_unique_codes(u1_strs)
                c_ids = u1_cids[inv1]

                trig = _pa_col(t1, "trigger_kind", np.uint8)
                slot = _pa_col(t1, "slot_id", np.uint8)
                dec_ns = _pa_col(t1, "decision_at_ns", np.int64)
                avail_ns = _pa_col(t1, "max_feature_available_at_ns", np.int64).copy()
                nx_avail_ns = _pa_col(t1, "entry_next_snap_avail_ns", np.int64)
                board = _pa_col(t1, "market_board", np.uint8)
                s_flags = _pa_col(t1, "state_flags", np.uint8)
                ex_flags = _pa_col(t1, "exit_lock_flags", np.uint32)
                pre_b1 = _pa_col(t1, "pre_bid1", np.float32)
                pre_a1 = _pa_col(t1, "pre_ask1", np.float32)
                t3m = _pa_col(t1, "turnover_3m_rmb", np.float32)
                is_grid_row = trig == 0

                g_idx = np.flatnonzero(is_grid_row)
                c1456_b = _pa_col(t1, "close_1456_bid1", np.float32)
                c1456_a = _pa_col(t1, "close_1456_ask1", np.float32)
                halted_row = (s_flags & FLAG_L1_HALTED) != 0
                day_grid_meta.append((
                    c_ids[g_idx].copy(),
                    slot[g_idx].copy(),
                    pre_b1[g_idx].copy(),
                    pre_a1[g_idx].copy(),
                    c1456_b[g_idx].copy(),
                    c1456_a[g_idx].copy(),
                    halted_row[g_idx].copy(),
                    t3m[g_idx].copy(),
                ))

                # 按 (code_id, slot_id) 严格仅向 trigger_kind==0 对齐 Phase 2 L2 特征（唤醒行硬置 valid_mask=0 / NaN！）
                codes_2_raw = t2.column("code").to_numpy(zero_copy_only=False)
                u2_raw, inv2 = np.unique(codes_2_raw, return_inverse=True)
                u2_cids = _intern_unique_codes([str(x) for x in u2_raw.tolist()])
                c2_ids = u2_cids[inv2]
                s2 = _pa_col(t2, "slot_id", np.uint8)
                n_tmp_c = len(tmp_codes)
                l2_key_map = np.full((n_tmp_c, n_slots), -1, dtype=np.int32)
                l2_key_map[c2_ids, s2] = np.arange(len(c2_ids), dtype=np.int32)

                n_r = len(c_ids)
                l2_valid = np.zeros(n_r, dtype=np.uint8)
                l2_mat = np.full((n_r, len(CUTOFF_L2_FEATURE_COLS)), np.nan, dtype=np.float32)
                l2_src_valid = _pa_col(t2, "valid_mask", np.uint8)
                l2_src_avail = _pa_col(t2, "max_l2_available_at_ns", np.int64)
                l2_src_mat = np.column_stack([_pa_col(t2, c, np.float32) for c in CUTOFF_L2_FEATURE_COLS])

                matched_l2_idx = l2_key_map[c_ids[g_idx], slot[g_idx]]
                ok_m = matched_l2_idx >= 0
                g_ok = g_idx[ok_m]
                m_ok = matched_l2_idx[ok_m]
                l2_valid[g_ok] = l2_src_valid[m_ok]
                l2_mat[g_ok] = l2_src_mat[m_ok]
                v_mask_g = l2_src_valid[m_ok] > 0
                avail_ns[g_ok[v_mask_g]] = np.maximum(avail_ns[g_ok[v_mask_g]], l2_src_avail[m_ok[v_mask_g]])
                if np.any(avail_ns > dec_ns):
                    raise RuntimeError(f"{d} Phase 1+2 拼接后出现 max_feature_available_at_ns > decision_at_ns")

                w_idx = np.flatnonzero(~is_grid_row)
                if len(w_idx) > 0 and (np.any(l2_valid[w_idx] != 0) or np.any(np.isfinite(l2_mat[w_idx]))):
                    wakeup_l2_nan_violations += 1

                u1_ind = np.array([ind_to_id.get(ref_by_dc.get((d, cs), {}).get("industry", "OTHER"), 0) for cs in u1_strs], dtype=np.int16)
                u1_log_mc = np.array([math.log1p(max(0.0, ref_by_dc.get((d, cs), {}).get("total_turnover", 0.0))) for cs in u1_strs], dtype=np.float32)
                ind_arr = u1_ind[inv1]
                log_mc = u1_log_mc[inv1]

                base_mat = np.column_stack([_pa_col(t1, c, np.float32) for c in BASE_SNAPSHOT_V2_COLS])
                auc_mat = np.column_stack([_pa_col(t1, c, np.float32) for c in AUCTION_TWO_SEG_COLS])
                etf_mat = np.column_stack([_pa_col(t1, c, np.float32) for c in ETF_159_LEAD_COLS])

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
                    "entry_1m_vwap": _pa_col(t1, "entry_1m_vwap", np.float32),
                    "entry_1m_volume": _pa_col(t1, "entry_1m_volume", np.float32),
                    "entry_next_bid1": _pa_col(t1, "entry_next_snap_bid1", np.float32),
                    "entry_next_ask1": _pa_col(t1, "entry_next_snap_ask1", np.float32),
                    "entry_buy_sweep_extra_bp": _pa_col(t1, "entry_buy_sweep_extra_bp", np.float32),
                    "entry_sell_sweep_extra_bp": _pa_col(t1, "entry_sell_sweep_extra_bp", np.float32),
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
                        row_chunk[f"exit_{h_name}_{suf}"] = _pa_col(t1, f"exit_{h_name}_{suf}", np.float32)
                chunks.append(row_chunk)

    if wakeup_l2_nan_violations > 0:
        raise RuntimeError("A5 违约：唤醒行被写入了非 NaN 的 Phase 2 L2 特征")

    # 2. 规范化全局有序股票表并原位重映射 code_id
    all_codes = sorted(tmp_codes)
    code_to_j = {c: i for i, c in enumerate(all_codes)}
    n_codes = len(all_codes)
    code_remap = np.array([code_to_j[c] for c in tmp_codes], dtype=np.int32)
    for ch in chunks:
        ch["code_id"] = code_remap[ch["code_id"]]

    cum_adj, terminal_mark = _compute_cum_adj_matrix(days, all_codes, ref_by_dc)
    ref_by_dc.clear()

    # 3. 运行 3 代表日因果不变性证明（早/中/尾含 14:45/14:50）后立即释放 3 日探针 DataFrame
    if not benchmark_only:
        out_dir.mkdir(parents=True, exist_ok=True)
        causal_proof = run_xshe_3day_causal_invariance_proof(
            panel_by_probe_day=probe_p1,
            l2_by_probe_day=probe_p2,
            code_to_j=code_to_j,
        )
        (out_dir / "xshe_causal_invariance_proof.json").write_bytes(_encode_json(causal_proof))
    probe_p1.clear()
    probe_p2.clear()

    # 4. 填充 F5 检查点网格与事前 20 日同时段 3m 成交额中位数
    ckpt_times_ns = np.array([*DECISION_CUTOFFS_NS_V2, PM_EXIT_SESS_NS], dtype=np.int64)
    n_ckpts = len(ckpt_times_ns)
    ckpt_bid1 = np.zeros((n_days, n_ckpts, n_codes), dtype=np.float64)
    ckpt_ask1 = np.zeros((n_days, n_ckpts, n_codes), dtype=np.float64)
    ckpt_halted = np.ones((n_days, n_codes), dtype=bool)
    turn3m_grid = np.full((n_days, n_slots, n_codes), np.nan, dtype=np.float64)
    prior20_turn3m = np.full((n_days, n_slots, n_codes), 500_000.0, dtype=np.float64)

    for t_d, (gc_tmp, gs, gb1, ga1, g1456b, g1456a, ghalt, gt3m) in enumerate(day_grid_meta):
        g_cid = code_remap[gc_tmp]
        ckpt_bid1[t_d, gs, g_cid] = gb1
        ckpt_ask1[t_d, gs, g_cid] = ga1
        ckpt_bid1[t_d, n_ckpts - 1, g_cid] = g1456b
        ckpt_ask1[t_d, n_ckpts - 1, g_cid] = g1456a
        ckpt_halted[t_d, g_cid] = ghalt
        turn3m_grid[t_d, gs, g_cid] = np.where(np.isfinite(gt3m), gt3m, np.nan)
    day_grid_meta.clear()

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        for t_d in range(1, n_days):
            lo = max(0, t_d - 20)
            med = np.nanmedian(turn3m_grid[lo:t_d], axis=0)
            prior20_turn3m[t_d] = np.where(np.isfinite(med) & (med > 0.0), med, 500_000.0)
    del turn3m_grid

    # 逐键 pop 拼接紧凑全局数组（严禁 2x 峰值内存复制！）
    chunk_keys = list(chunks[0].keys())
    data: dict[str, np.ndarray] = {}
    for k in chunk_keys:
        data[k] = np.concatenate([ch.pop(k) for ch in chunks], axis=0)
    del chunks
    gc.collect()
    t_load_s = time.monotonic() - t_start
    print(f"[XSHE Load] 425d compact arrays built in {t_load_s:.1f}s (rows={len(data['day_idx'])}, rss_peak={_peak_rss_gib():.2f}GiB)", flush=True)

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
    base_valid_mask = book_valid & (~halted_f) & (~st_f)
    prior_liq = prior20_turn3m[day_idx, slot_id, code_id]
    del prior20_turn3m
    oof_day_start = day_to_idx[oof_dates[0]]
    oof_mask = day_idx >= oof_day_start

    # 一次性构建 F5 顺延表、全局截面索引、月折整数编码与整型 section_code（消除千万级 f-string 分配）
    f5_tables = build_f5_forward_checkpoint_tables(
        days, ckpt_times_ns, ckpt_bid1, ckpt_ask1, ckpt_halted, cum_adj, terminal_mark
    )
    section_map, grid_by_slot = _build_market_section_indices(
        day_idx=day_idx, slot_id=slot_id, is_grid=is_grid, n_days=n_days, n_slots=n_slots,
    )
    grid_day_all_rows, grid_day_slot_rows = _build_grid_valid_day_sections(
        day_idx=day_idx, slot_id=slot_id, base_grid_valid=(is_grid & base_valid_mask), n_days=n_days, n_slots=n_slots,
    )

    oof_months = sorted({d[:7] for d in oof_dates})
    month_first_day_idx = {ym: day_to_idx[min(d for d in oof_dates if d[:7] == ym)] for ym in oof_months}
    max_fd_idx = max(month_first_day_idx.values())
    ym_to_id = {ym: i for i, ym in enumerate(oof_months)}
    day_ym_id = np.array([ym_to_id.get(d[:7], -1) for d in days], dtype=np.int16)
    row_ym_id = day_ym_id[day_idx]
    sec_code_all = (day_idx.astype(np.int32) * 32 + slot_id.astype(np.int32))

    # 预先构建跨期限只读常量列与事件资格索引
    oof_grid_mask = oof_mask & is_grid & base_valid_mask
    spread_bp = data["base_X"][:, BASE_SNAPSHOT_V2_COLS.index("snap_spread_bp")].astype(np.float64)
    dist_up_bp = data["base_X"][:, BASE_SNAPSHOT_V2_COLS.index("dist_to_limit_up_bp")].astype(np.float64)
    dist_dn_bp = data["base_X"][:, BASE_SNAPSHOT_V2_COLS.index("dist_to_limit_down_bp")].astype(np.float64)
    l10_imb = data["base_X"][:, BASE_SNAPSHOT_V2_COLS.index("snap_l10_imb")].astype(np.float64)
    half_tick_bp = 50.0 / np.maximum(np.where(np.isfinite(pre_mid), pre_mid, 10.0), 0.1)
    eff_half_spread_bp = np.maximum(0.5 * np.nan_to_num(spread_bp, nan=100.0), half_tick_bp)
    late_pm_imb = np.where(dec_ns >= (14 * 60 + 35) * MINUTE_NS, np.nan_to_num(l10_imb, nan=0.0), 0.0).astype(np.float32)

    base_hazard_idx = tuple(
        BASE_SNAPSHOT_V2_COLS.index(c)
        for c in ("dist_to_limit_up_bp", "dist_to_limit_down_bp", "ret_from_open_bp",
                  "snap_l1_imb", "snap_l10_imb", "snap_flow_signed_60s", "snap_spread_bp")
    )
    board_is_chi = (data["market_board"] == 3).astype(np.float32)
    max_spread_cap = np.where(data["market_board"] == 3, 55.0, 35.0)
    eligible_gate_base = base_valid_mask & np.isfinite(spread_bp) & (spread_bp <= max_spread_cap)
    elig_oof_idx = np.flatnonzero(oof_mask & eligible_gate_base)
    sec_code_elig = sec_code_all[elig_oof_idx]
    sec_code_elig_obj = sec_code_elig.astype(object)
    eff_half_spread_elig = eff_half_spread_bp[elig_oof_idx]
    e_in_b_lock = (data["state_flags"] & FLAG_ENTRY_1M_BUY_LOCKED) != 0
    e_in_s_lock = (data["state_flags"] & FLAG_ENTRY_1M_SELL_LOCKED) != 0
    e_nx_b_lock = (data["state_flags"] & FLAG_ENTRY_NEXT_BUY_LOCKED) != 0
    e_nx_s_lock = (data["state_flags"] & FLAG_ENTRY_NEXT_SELL_LOCKED) != 0
    min_dist_lim_bp = np.minimum(
        np.nan_to_num(dist_up_bp, nan=NO_LIMIT_DIST_BP),
        np.nan_to_num(dist_dn_bp, nan=NO_LIMIT_DIST_BP),
    )
    probe_sec = np.flatnonzero(oof_grid_mask & (day_idx == oof_day_start) & (slot_id == 1))

    # 预先预索引各月折测试下标与月度训练桶（保持 C-order 零复制，供精确月桶 med/sd 与并发 15 折复用）
    fold_te_indices: dict[str, np.ndarray] = {
        ym: np.flatnonzero((row_ym_id == ym_to_id[ym]) & base_valid_mask)
        for ym in oof_months
    }
    fold_fds_sorted = sorted(month_first_day_idx.values())
    month_first_day_pairs = [(ym_to_id[ym], month_first_day_idx[ym]) for ym in oof_months]
    fold_bucket_indices: list[np.ndarray] = []
    prev_fd = -1
    for fd in fold_fds_sorted:
        b_mask = (day_idx < fd) & base_valid_mask if prev_fd < 0 else (day_idx >= prev_fd) & (day_idx < fd) & base_valid_mask
        fold_bucket_indices.append(np.flatnonzero(b_mask))
        prev_fd = fd

    base_X = data["base_X"]
    static_cand_X = np.hstack([data["auc_X"], data["etf_X"], data["l2_X"]])
    n_static_cand = static_cand_X.shape[1]
    static_aux_X = np.hstack([static_cand_X, late_pm_imb[:, None], board_is_chi[:, None]])
    cand_name_to_idx = {c: i for i, c in enumerate(XSHE_CANDIDATE_INCREMENTAL_COLS)}

    t_sc0 = time.monotonic()
    base_ms_cache = _MonthlyBucketMedSdCache(base_X, fold_bucket_indices, n_workers=12)
    static_aux_ms_cache = _MonthlyBucketMedSdCache(static_aux_X, fold_bucket_indices, n_workers=12)
    t_static_cache_s = time.monotonic() - t_sc0
    print(
        f"[XSHE Prebuild] static exact med/sd cache built in {t_static_cache_s:.1f}s "
        f"(cols={base_X.shape[1]}+{static_aux_X.shape[1]}, rss_peak={_peak_rss_gib():.2f}GiB)",
        flush=True,
    )

    selected_horizons = tuple(HORIZON_NAMES_V2) if horizons_subset is None else tuple(horizons_subset)
    horizon_pairs = [(HORIZON_NAMES_V2.index(h), h) for h in selected_horizons]
    eff_workers = max(1, min(int(max_horizon_workers), len(horizon_pairs)))

    def _eval_one_xshe_horizon(h_pair: tuple[int, str]) -> dict[str, Any]:
        h_i, h_name = h_pair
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

        ex_both_ok = np.isfinite(ex_b1) & np.isfinite(ex_a1) & (ex_b1 > 0.0) & (ex_a1 >= ex_b1)
        ex_mid = np.where(ex_both_ok, 0.5 * (ex_b1 + ex_a1), np.nan)
        buy_imm_ok = (ex_b1 > 0.0) & np.isfinite(ex_b1)
        sell_imm_ok = (ex_a1 > 0.0) & np.isfinite(ex_a1)
        ex_1m_no_vol = ~(np.isfinite(ex_vol) & (ex_vol > 0.0) & np.isfinite(ex_vwap) & (ex_vwap > 0.0))
        need_f5_b = (~buy_imm_ok) | ex_1m_buy_lock | ex_nx_buy_lock | ex_1m_no_vol | (~(np.isfinite(ex_nx_b1) & (ex_nx_b1 > 0.0)))
        need_f5_s = (~sell_imm_ok) | ex_1m_sell_lock | ex_nx_sell_lock | ex_1m_no_vol | (~(np.isfinite(ex_nx_a1) & (ex_nx_a1 > 0.0)))

        t_f50 = time.monotonic()
        with ThreadPoolExecutor(max_workers=2) as f5_pool:
            fut_b = f5_pool.submit(
                _lookup_f5_settlement_sparse,
                f5_tables, side_tag="buy", need_mask=need_f5_b,
                day_idx=day_idx, t_exit_ns=t_exit_ns, code_id=code_id,
                default_px=np.where(buy_imm_ok, ex_b1, pre_mid),
                ckpt_times_ns=ckpt_times_ns, cum_adj=cum_adj, terminal_mark_unadj=terminal_mark,
            )
            fut_s = f5_pool.submit(
                _lookup_f5_settlement_sparse,
                f5_tables, side_tag="sell", need_mask=need_f5_s,
                day_idx=day_idx, t_exit_ns=t_exit_ns, code_id=code_id,
                default_px=np.where(sell_imm_ok, ex_a1, pre_mid),
                ckpt_times_ns=ckpt_times_ns, cum_adj=cum_adj, terminal_mark_unadj=terminal_mark,
            )
            f5_b_day, f5_b_clk, f5_b_clean, f5_b_exec = fut_b.result()
            f5_s_day, f5_s_clk, f5_s_clean, f5_s_exec = fut_s.result()
        t_f5_s = time.monotonic() - t_f50

        buy_clean_px = np.where(ex_both_ok, ex_mid, np.where(buy_imm_ok, ex_b1, f5_b_clean))
        buy_gross_bp = np.where(
            np.isfinite(pre_mid) & (pre_mid > 0.0) & np.isfinite(buy_clean_px) & (buy_clean_px > 0.0),
            (buy_clean_px / pre_mid - 1.0) * 1e4,
            0.0,
        )
        buy_mat_day = np.where(buy_imm_ok, day_idx, f5_b_day).astype(np.int32)
        buy_f5_def = (~buy_imm_ok) | ex_nx_buy_lock

        sell_clean_px = np.where(ex_both_ok, ex_mid, np.where(sell_imm_ok, ex_a1, f5_s_clean))
        sell_gross_bp = np.where(
            np.isfinite(pre_mid) & (pre_mid > 0.0) & np.isfinite(sell_clean_px) & (sell_clean_px > 0.0),
            (pre_mid / sell_clean_px - 1.0) * 1e4,
            0.0,
        )
        sell_mat_day = np.where(sell_imm_ok, day_idx, f5_s_day).astype(np.int32)
        sell_f5_def = (~sell_imm_ok) | ex_nx_sell_lock

        mat_day_both = np.maximum(buy_mat_day, sell_mat_day)
        t_cr0 = time.monotonic()
        resid_bp, _, y_std = compute_fast_clean_residuals(
            day_idx=day_idx, slot_id=slot_id, is_grid=is_grid,
            gross_clean_bp=buy_gross_bp, maturity_day_idx=mat_day_both,
            industry_id=data["ind_id"], log_mcap=data["log_mcap"],
            n_days=n_days, n_slots=n_slots,
            precomputed_sections=section_map,
        )
        t_cr_s = time.monotonic() - t_cr0

        t_sv0 = time.monotonic()
        stock_vol_bp = compute_fast_stock_ex_ante_vol_bp(
            day_idx=day_idx, code_id=code_id, slot_id=slot_id, is_grid=is_grid,
            gross_clean_bp=buy_gross_bp, maturity_day_idx=mat_day_both,
            n_days=n_days, n_codes=n_codes, n_slots=n_slots,
            precomputed_grid_by_slot=grid_by_slot,
        )
        t_sv_s = time.monotonic() - t_sv0
        if len(probe_sec) >= 5:
            assert_individual_vol_scaling(stock_vol_bp[probe_sec], np.full(len(probe_sec), "probe_sec", dtype=object))

        oof_resid_copy = resid_bp[oof_grid_mask].astype(np.float64, copy=True)
        oof_lock_copy = (buy_f5_def | sell_f5_def)[oof_grid_mask].copy() if h_name == "5m" else None

        tick_burden = (half_tick_bp / np.maximum(stock_vol_bp, 3.0)).astype(np.float32)
        signed_lim_vol = (min_dist_lim_bp / np.maximum(stock_vol_bp, 3.0)).astype(np.float32)
        cand_X = np.hstack([static_cand_X, np.column_stack([tick_burden, late_pm_imb, signed_lim_vol])])
        haz_extra_X = np.column_stack([tick_burden, signed_lim_vol, board_is_chi])

        print(
            f"[XSHE Stage h={h_name}] prep done: f5={t_f5_s:.1f}s (b={int(need_f5_b.sum())} s={int(need_f5_s.sum())}) "
            f"clean_resid={t_cr_s:.1f}s stock_vol={t_sv_s:.1f}s rss_peak={_peak_rss_gib():.2f}GiB",
            flush=True,
        )

        # 按 (day, slot) 截面 + 折边界成熟跃迁一次预计算全部正交 RankIC（零单股退市击穿，多线程并发）
        t_adm0 = time.monotonic()
        adm_index = PrecomputedFoldAdmissionIndex(
            day_all_rows=grid_day_all_rows,
            day_slot_rows=grid_day_slot_rows,
            mat_day_both=mat_day_both,
            base_X=base_X,
            cand_X=cand_X,
            cand_names=XSHE_CANDIDATE_INCREMENTAL_COLS,
            y_resid=resid_bp,
            train_days_str=days,
            fold_first_day_indices=fold_fds_sorted,
            n_workers=10,
        )
        t_adm_pre_s = time.monotonic() - t_adm0

        # 复用跨期限静态特征月桶缓存 + 仅对 2 个动态波动率派生列按月桶排序（0-ULP 精确匹配）
        t_ms0 = time.monotonic()
        excl_by_fold = [
            np.flatnonzero((day_idx < fd) & base_valid_mask & (mat_day_both >= fd))
            for fd in fold_fds_sorted
        ]
        dyn_2_X = np.column_stack([tick_burden, signed_lim_vol])
        med_b_all, sd_b_all = base_ms_cache.query_by_excl(base_X, excl_by_fold, n_workers=12)
        med_sa, sd_sa = static_aux_ms_cache.query_by_excl(static_aux_X, excl_by_fold, n_workers=12)
        med_dyn, sd_dyn = _precompute_exact_med_sd_by_fold(dyn_2_X, fold_bucket_indices, excl_by_fold, n_workers=2)
        med_c_all = np.column_stack([med_sa[:, :n_static_cand], med_dyn[:, 0], med_sa[:, n_static_cand], med_dyn[:, 1]])
        sd_c_all = np.column_stack([sd_sa[:, :n_static_cand], sd_dyn[:, 0], sd_sa[:, n_static_cand], sd_dyn[:, 1]])
        med_hx_all = np.column_stack([med_dyn[:, 0], med_dyn[:, 1], med_sa[:, n_static_cand + 1]])
        sd_hx_all = np.column_stack([sd_dyn[:, 0], sd_dyn[:, 1], sd_sa[:, n_static_cand + 1]])
        del dyn_2_X, med_sa, sd_sa, med_dyn, sd_dyn
        t_med_pre_s = time.monotonic() - t_ms0

        print(
            f"[XSHE Stage h={h_name}] adm_pre={t_adm_pre_s:.1f}s med_sd_pre={t_med_pre_s:.1f}s "
            f"(secs={adm_index.total_sections_seen}, static={adm_index.static_sections_computed}, "
            f"dyn_secs={adm_index.dynamic_sections_computed}, open_filtered={adm_index.open_rows_filtered}, "
            f"rss_peak={_peak_rss_gib():.2f}GiB)",
            flush=True,
        )

        pred_b0 = np.zeros(len(day_idx), dtype=np.float64)
        pred_b1 = np.zeros(len(day_idx), dtype=np.float64)
        p_lock_b0_buy = np.zeros(len(day_idx), dtype=np.float64)
        p_lock_b0_sell = np.zeros(len(day_idx), dtype=np.float64)
        p_lock_b1_buy = np.zeros(len(day_idx), dtype=np.float64)
        p_lock_b1_sell = np.zeros(len(day_idx), dtype=np.float64)
        loss_buy_arr = np.zeros(len(day_idx), dtype=np.float64)
        loss_sell_arr = np.zeros(len(day_idx), dtype=np.float64)

        # 先瞬时查询全部 15 折准入集（~0.02s），再多线程并行拟合 15 个互不相交月折！
        fold_jobs: list[tuple[int, str, int, np.ndarray, np.ndarray, list[int], dict[str, Any]]] = []
        t_aq0 = time.monotonic()
        for k_f, ym in enumerate(oof_months):
            fd = month_first_day_idx[ym]
            te_idx = fold_te_indices[ym]
            tr_mask_full = (day_idx < fd) & base_valid_mask
            tr_idx = np.flatnonzero(tr_mask_full & (mat_day_both < fd))
            if len(te_idx) == 0 or len(tr_idx) < 500:
                continue
            admitted_cols, adm_detail = adm_index.admit_fold(fd)
            adm_idx = [cand_name_to_idx[c] for c in admitted_cols]
            audit_entry = {
                "fold_month": ym,
                "first_day_k": days[fd],
                "cross_fold_f5_truncated_rows": int(len(excl_by_fold[k_f])),
                **adm_detail,
            }
            fold_jobs.append((k_f, ym, fd, tr_idx, te_idx, adm_idx, audit_entry))
        t_admit_q_s = time.monotonic() - t_aq0
        adm_hits = adm_index.admit_cache_hit_folds
        adm_fb = adm_index.admit_fallback_folds
        fold_audit_h = [job[6] for job in fold_jobs]
        del adm_index

        def _run_one_xshe_fold(job: tuple[int, str, int, np.ndarray, np.ndarray, list[int], dict[str, Any]]) -> dict[str, float]:
            k_f, _, _, tr_idx, te_idx, adm_idx, _ = job
            lt: dict[str, float] = {"med_sd": 0.0, "ridge": 0.0, "tree": 0.0, "hazard": 0.0}
            p0, p1, pb0_b, pb0_s, pb1_b, pb1_s, lb_b, lb_s = _fit_predict_fold_models_fast(
                base_X=base_X,
                cand_X=cand_X,
                haz_extra_X=haz_extra_X,
                haz_base_idx=base_hazard_idx,
                adm_idx=adm_idx,
                tr_idx=tr_idx,
                te_idx=te_idx,
                y_std=y_std,
                buy_f5_def=buy_f5_def,
                sell_f5_def=sell_f5_def,
                buy_gross_bp=buy_gross_bp,
                sell_gross_bp=sell_gross_bp,
                precomputed_med_sd=(med_b_all[k_f], sd_b_all[k_f], med_c_all[k_f], sd_c_all[k_f], med_hx_all[k_f], sd_hx_all[k_f]),
                timings=lt,
            )
            pred_b0[te_idx] = p0
            pred_b1[te_idx] = p1
            p_lock_b0_buy[te_idx], p_lock_b0_sell[te_idx] = pb0_b, pb0_s
            p_lock_b1_buy[te_idx], p_lock_b1_sell[te_idx] = pb1_b, pb1_s
            loss_buy_arr[te_idx], loss_sell_arr[te_idx] = lb_b, lb_s
            return lt

        t_fit0 = time.monotonic()
        eff_fw = max(1, min(int(max_fold_workers), len(fold_jobs))) if fold_jobs else 1
        if eff_fw == 1:
            fold_t_list = [_run_one_xshe_fold(j) for j in fold_jobs]
        else:
            with ThreadPoolExecutor(max_workers=eff_fw) as f_pool:
                fold_t_list = list(f_pool.map(_run_one_xshe_fold, fold_jobs))
        t_fit_s = time.monotonic() - t_fit0
        fit_timings = {
            k: sum(d[k] for d in fold_t_list)
            for k in ("med_sd", "ridge", "tree", "hazard")
        }
        del cand_X, haz_extra_X, fold_jobs, excl_by_fold
        print(
            f"[XSHE Stage h={h_name}] 15-fold wall={t_fit_s:.1f}s (workers={eff_fw}, admit_q={t_admit_q_s:.2f}s hits={adm_hits} fb={adm_fb}, "
            f"cpu_sum: ridge={fit_timings['ridge']:.1f}s tree={fit_timings['tree']:.1f}s hazard={fit_timings['hazard']:.1f}s, "
            f"rss_peak={_peak_rss_gib():.2f}GiB)",
            flush=True,
        )

        t_pava0 = time.monotonic()
        with ThreadPoolExecutor(max_workers=2) as pv_arm_pool:
            fut_p0 = pv_arm_pool.submit(
                _monthly_fold_pava_calibrate_stream,
                day_idx=day_idx, row_ym_id=row_ym_id, month_first_day_pairs=month_first_day_pairs,
                maturity_day_idx=mat_day_both, is_grid=is_grid,
                raw_score=pred_b0, y_std=y_std, oof_mask=oof_mask,
            )
            fut_p1 = pv_arm_pool.submit(
                _monthly_fold_pava_calibrate_stream,
                day_idx=day_idx, row_ym_id=row_ym_id, month_first_day_pairs=month_first_day_pairs,
                maturity_day_idx=mat_day_both, is_grid=is_grid,
                raw_score=pred_b1, y_std=y_std, oof_mask=oof_mask,
            )
            cal_b0 = fut_p0.result()
            cal_b1 = fut_p1.result()
        t_pava_s = time.monotonic() - t_pava0

        stock_vol_elig = stock_vol_bp[elig_oof_idx]
        loss_b_elig = loss_buy_arr[elig_oof_idx]
        loss_s_elig = loss_sell_arr[elig_oof_idx]

        def _build_arm_events(
            cal_z: np.ndarray,
            p_l_buy: np.ndarray,
            p_l_sell: np.ndarray,
        ) -> tuple[list[SignalEvent], list[SignalEvent]]:
            if len(elig_oof_idx) == 0:
                return [], []
            cz = cal_z[elig_oof_idx]
            # 数学必然剪枝：|cz| * sigma_stock <= FEE_BP 时因 half_spread>0 且 hazard>=0 必然 e_buy<0 且 e_sell<0
            cand_pos = np.flatnonzero((np.abs(cz) * stock_vol_elig) > FEE_BP)
            if len(cand_pos) == 0:
                return [], []
            cz_c = cz[cand_pos]
            vol_c = stock_vol_elig[cand_pos]
            sec_c = sec_code_elig_obj[cand_pos]
            hs_c = eff_half_spread_elig[cand_pos]
            c_rows = elig_oof_idx[cand_pos]
            e_buy = restore_stock_net_edge_bp(
                cz_c, vol_c, sec_c,
                fee_bp=FEE_BP, half_spread_bp=hs_c,
                lock_prob=p_l_buy[c_rows], lock_cond_loss_bp=loss_b_elig[cand_pos],
            )
            e_sell = restore_stock_net_edge_bp(
                -cz_c, vol_c, sec_c,
                fee_bp=FEE_BP, half_spread_bp=hs_c,
                lock_prob=p_l_sell[c_rows], lock_cond_loss_bp=loss_s_elig[cand_pos],
            )
            best_edge = np.maximum(e_buy, e_sell)
            pick = best_edge > 0.0
            sel = c_rows[pick]
            if len(sel) == 0:
                return [], []
            side_is_buy_l = (e_buy[pick] >= e_sell[pick]).tolist()
            sel_edge_l = best_edge[pick].tolist()

            d_l = day_idx[sel].tolist()
            c_l = code_id[sel].tolist()
            b_l = data["market_board"][sel].tolist()
            dec_l = dec_ns[sel].tolist()
            av_l = avail_ns[sel].tolist()
            ex_ns_l = t_exit_ns[sel].tolist()
            pb1_l = pre_b1[sel].tolist()
            pa1_l = pre_a1[sel].tolist()
            pmid_l = pre_mid[sel].tolist()
            pliq_l = prior_liq[sel].tolist()
            e1v_l = data["entry_1m_vwap"][sel].tolist()
            e1vol_l = data["entry_1m_volume"][sel].tolist()
            exv_l = ex_vwap[sel].tolist()
            exvol_l = ex_vol[sel].tolist()
            exb1_l = ex_b1[sel].tolist()
            exa1_l = ex_a1[sel].tolist()
            exnxb1_l = ex_nx_b1[sel].tolist()
            exnxa1_l = ex_nx_a1[sel].tolist()
            exnxbsw_l = ex_nx_b_sw[sel].tolist()
            exnxssw_l = ex_nx_s_sw[sel].tolist()
            enxav_l = data["entry_next_avail_ns"][sel].tolist()
            enxb1_l = data["entry_next_bid1"][sel].tolist()
            enxa1_l = data["entry_next_ask1"][sel].tolist()
            enxbsw_l = data["entry_buy_sweep_extra_bp"][sel].tolist()
            enxssw_l = data["entry_sell_sweep_extra_bp"][sel].tolist()
            einb_l = e_in_b_lock[sel].tolist()
            eins_l = e_in_s_lock[sel].tolist()
            enxb_l = e_nx_b_lock[sel].tolist()
            enxs_l = e_nx_s_lock[sel].tolist()
            ex1b_l = ex_1m_buy_lock[sel].tolist()
            ex1s_l = ex_1m_sell_lock[sel].tolist()
            exnb_l = ex_nx_buy_lock[sel].tolist()
            exns_l = ex_nx_sell_lock[sel].tolist()
            f5bd_l = f5_b_day[sel].tolist()
            f5sd_l = f5_s_day[sel].tolist()
            f5bc_l = f5_b_clk[sel].tolist()
            f5sc_l = f5_s_clk[sel].tolist()
            f5be_l = f5_b_exec[sel].tolist()
            f5se_l = f5_s_exec[sel].tolist()
            tm_l = terminal_mark[day_idx[sel], code_id[sel]].tolist()

            ev_std: list[SignalEvent] = []
            ev_nx: list[SignalEvent] = []
            for k_p in range(len(sel)):
                is_b = bool(side_is_buy_l[k_p])
                side_s = "buy" if is_b else "sell"
                d_str = days[d_l[k_p]]
                c_str = all_codes[c_l[k_p]]
                b_str = BOARD_CODES_V2[b_l[k_p]]
                t_d_ns = dec_l[k_p]
                t_av_ns = av_l[k_p]
                t_ex_ns = ex_ns_l[k_p]
                sc_v = float(sel_edge_l[k_p])

                f5_d_i = f5bd_l[k_p] if is_b else f5sd_l[k_p]
                f5_d_str = "open" if f5_d_i >= n_days else days[f5_d_i]
                f5_clk_i = f5bc_l[k_p] if is_b else f5sc_l[k_p]
                f5_px_val = float(f5be_l[k_p] if is_b else f5se_l[k_p])
                tm_px = float(tm_l[k_p])
                if not (math.isfinite(tm_px) and tm_px > 0.0):
                    tm_px = float(pmid_l[k_p])
                f5_px_clean = f5_px_val if (math.isfinite(f5_px_val) and f5_px_val > 0.0) else tm_px

                ev_std.append(SignalEvent(
                    date=d_str, code=c_str, side=side_s, score=sc_v,
                    max_feature_available_at_ns=t_av_ns,
                    decision_at_ns=t_d_ns,
                    exec_window_start_ns=t_d_ns + 1,
                    exec_window_end_ns=t_d_ns + 60 * SECOND_NS,
                    exit_decision_at_ns=t_ex_ns,
                    pre_bid1=float(pb1_l[k_p]), pre_ask1=float(pa1_l[k_p]),
                    prior_20d_3m_turnover_median_rmb=float(pliq_l[k_p]),
                    pre_halted=False, board=b_str,
                    entry_1m_vwap=float(e1v_l[k_p]),
                    entry_1m_volume=float(e1vol_l[k_p]),
                    entry_1m_locked=bool(einb_l[k_p] if is_b else eins_l[k_p]),
                    exit_1m_vwap=float(exv_l[k_p]),
                    exit_1m_volume=float(exvol_l[k_p]),
                    exit_1m_locked=bool(ex1b_l[k_p] if is_b else ex1s_l[k_p]),
                    exit_bid1=float(exb1_l[k_p]), exit_ask1=float(exa1_l[k_p]),
                    exit_halted=False,
                    adj_ratio=1.0,
                    f5_exit_price=f5_px_clean, f5_exit_date=f5_d_str, f5_exit_clock_ns=f5_clk_i,
                    delisted=False, terminal_mark_price=tm_px,
                ))

                nx_av = enxav_l[k_p]
                nx_locked_side = bool(enxb_l[k_p] if is_b else enxs_l[k_p])
                if nx_av <= t_d_ns or nx_av >= t_ex_ns:
                    nx_av = t_d_ns + 3 * SECOND_NS
                    nx_locked_side = True
                ex_nx_locked_side = bool(exnb_l[k_p] if is_b else exns_l[k_p])
                ev_nx.append(SignalEvent(
                    date=d_str, code=c_str, side=side_s, score=sc_v,
                    max_feature_available_at_ns=t_av_ns,
                    decision_at_ns=t_d_ns,
                    exec_window_start_ns=t_d_ns + 1,
                    exec_window_end_ns=t_d_ns + 60 * SECOND_NS,
                    exit_decision_at_ns=t_ex_ns,
                    pre_bid1=float(pb1_l[k_p]), pre_ask1=float(pa1_l[k_p]),
                    prior_20d_3m_turnover_median_rmb=float(pliq_l[k_p]),
                    pre_halted=False, board=b_str,
                    exit_bid1=0.0 if (is_b and ex_nx_locked_side) else float(exnxb1_l[k_p]),
                    exit_ask1=0.0 if ((not is_b) and ex_nx_locked_side) else float(exnxa1_l[k_p]),
                    exit_halted=False,
                    next_snap_avail_ns=nx_av,
                    next_snap_bid1=float(enxb1_l[k_p]),
                    next_snap_ask1=float(enxa1_l[k_p]),
                    next_snap_locked=nx_locked_side,
                    entry_book_sweep_extra_bp=float(enxbsw_l[k_p] if is_b else enxssw_l[k_p]),
                    exit_book_sweep_extra_bp=float(exnxssw_l[k_p] if is_b else exnxbsw_l[k_p]),
                    adj_ratio=1.0,
                    f5_exit_price=f5_px_clean, f5_exit_date=f5_d_str, f5_exit_clock_ns=f5_clk_i,
                    delisted=False, terminal_mark_price=tm_px,
                ))
            return ev_std, ev_nx

        t_ev0 = time.monotonic()
        b0_std, b0_nx = _build_arm_events(cal_b0, p_lock_b0_buy, p_lock_b0_sell)
        b1_std, b1_nx = _build_arm_events(cal_b1, p_lock_b1_buy, p_lock_b1_sell)
        t_bld_s = time.monotonic() - t_ev0
        print(
            f"[XSHE Stage h={h_name}] pava={t_pava_s:.1f}s build_ev={t_bld_s:.1f}s "
            f"(b0={len(b0_std)}, b1={len(b1_std)}, rss_peak={_peak_rss_gib():.2f}GiB)",
            flush=True,
        )

        t_anc0 = time.monotonic()
        anc_jobs: list[tuple[Sequence[SignalEvent], str]] = [
            (b0_std, "stage3_100k_compromise"),
            (b0_nx, "stage3_100k_compromise"),
            (b1_std, "stage3_100k_compromise"),
            (b1_nx, "stage3_100k_compromise"),
            (b0_std, "stage2_unit"),
            (b0_nx, "stage2_unit"),
            (b1_std, "stage2_unit"),
            (b1_nx, "stage2_unit"),
        ]
        anc_reps = _eval_dual_anchor_jobs_parallel(
            anc_jobs,
            oof_dates=oof_dates,
            book_depth=book_depth,
            allow_fork=(eff_workers == 1),
        )
        mode_results: dict[str, Any] = {}
        primary_cmp_local: dict[str, Any] | None = None
        for m_i, p_mode in enumerate(("stage3_100k_compromise", "stage2_unit")):
            off = 4 * m_i
            r0_std, r0_nx, r1_std, r1_nx = anc_reps[off:off + 4]
            rep_b0 = DualAnchorReport(
                position_mode=p_mode,
                oof_dates=r0_std.oof_dates,
                neutral_vwap=r0_std.neutral_vwap,
                pessimistic_touch=r0_std.pessimistic_touch,
                causal_next_snap_taker=r0_nx.causal_next_snap_taker,
                passive_vwap_unpenalized=r0_std.passive_vwap_unpenalized,
                kernel_sha256=r0_std.kernel_sha256,
                database_queries=0,
            )
            rep_b1 = DualAnchorReport(
                position_mode=p_mode,
                oof_dates=r1_std.oof_dates,
                neutral_vwap=r1_std.neutral_vwap,
                pessimistic_touch=r1_std.pessimistic_touch,
                causal_next_snap_taker=r1_nx.causal_next_snap_taker,
                passive_vwap_unpenalized=r1_std.passive_vwap_unpenalized,
                kernel_sha256=r1_std.kernel_sha256,
                database_queries=0,
            )
            cmp = compare_dual_anchor_reports(
                rep_b0, rep_b1,
                baseline_gating=TRACK_B_SYMMETRIC_GATING,
                candidate_gating=TRACK_B_SYMMETRIC_GATING,
                varied_dimension="features",
            )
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
                primary_cmp_local = cmp

        t_anc_s = time.monotonic() - t_anc0
        wall_h = time.monotonic() - t_h0
        print(
            f"[XSHE Eval] horizon={h_name} finished in {wall_h:.1f}s "
            f"(f5={t_f5_s:.1f}s cr={t_cr_s:.1f}s sv={t_sv_s:.1f}s adm_pre={t_adm_pre_s:.1f}s "
            f"med_sd={t_med_pre_s:.1f}s fit={t_fit_s:.1f}s pava={t_pava_s:.1f}s bld={t_bld_s:.1f}s anc={t_anc_s:.1f}s, "
            f"b0={len(b0_std)}, b1={len(b1_std)}, rss_peak={_peak_rss_gib():.2f}GiB)",
            flush=True,
        )
        return {
            "h_name": h_name,
            "summary": {"horizon": h_name, "eval_wall_s": wall_h, "modes": mode_results},
            "fold_audit": fold_audit_h,
            "oof_resid": oof_resid_copy,
            "oof_lock": oof_lock_copy,
            "primary_cmp": primary_cmp_local,
        }

    t_all_h0 = time.monotonic()
    if eff_workers == 1:
        h_outputs = [_eval_one_xshe_horizon(hp) for hp in horizon_pairs]
    else:
        with ThreadPoolExecutor(max_workers=eff_workers) as h_pool:
            h_outputs = list(h_pool.map(_eval_one_xshe_horizon, horizon_pairs))
    t_all_h_s = time.monotonic() - t_all_h0
    del base_ms_cache, static_aux_ms_cache, static_aux_X, sec_code_elig_obj
    gc.collect()

    horizons_summary: dict[str, Any] = {}
    fold_admission_audit_all: dict[str, Any] = {}
    clean_resid_by_h_oof_grid: dict[str, np.ndarray] = {}
    lock_flag_primary_oof_grid: np.ndarray | None = None
    primary_cmp_s3: dict[str, Any] | None = None
    for ho in h_outputs:
        hn = ho["h_name"]
        horizons_summary[hn] = ho["summary"]
        fold_admission_audit_all[hn] = ho["fold_audit"]
        clean_resid_by_h_oof_grid[hn] = ho["oof_resid"]
        if ho["oof_lock"] is not None:
            lock_flag_primary_oof_grid = ho["oof_lock"]
        if ho["primary_cmp"] is not None:
            primary_cmp_s3 = ho["primary_cmp"]
    del h_outputs

    # 6. 独立全 308 日正交因子海选台账 (FactorScreenLedger -> factor_screen_ledger_xshe_rclock.json)
    t_fb0 = time.monotonic()
    og_idx = np.flatnonzero(oof_grid_mask)
    cand_dict_oof = {
        **{c: data["auc_X"][og_idx, i] for i, c in enumerate(AUCTION_TWO_SEG_COLS)},
        **{c: data["etf_X"][og_idx, i] for i, c in enumerate(ETF_159_LEAD_COLS)},
        **{c: data["l2_X"][og_idx, i] for i, c in enumerate(CUTOFF_L2_FEATURE_COLS)},
        "late_pm_1435_1450_book_imbalance": late_pm_imb[og_idx],
    }
    factor_batch_report = _evaluate_orthogonal_factor_batch_fast(
        day_idx=day_idx[og_idx],
        slot_id=slot_id[og_idx],
        days=days,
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
    t_fb_s = time.monotonic() - t_fb0
    print(f"[XSHE FactorBatch] 308d x 18 slots x {len(cand_dict_oof)} factors finished in {t_fb_s:.1f}s (rss_peak={_peak_rss_gib():.2f}GiB)", flush=True)

    if benchmark_only:
        return {
            "schema": "t0fp.trackb.xshe_phase3_benchmark.v1",
            "database_queries": 0,
            "load_wall_s": t_load_s + t_static_cache_s,
            "static_med_sd_cache_wall_s": t_static_cache_s,
            "horizons_evaluated": list(selected_horizons),
            "horizons_wall_s": t_all_h_s,
            "factor_batch_wall_s": t_fb_s,
            "total_wall_s": time.monotonic() - t_start,
            "peak_rss_gib": _peak_rss_gib(),
            "max_horizon_workers": eff_workers,
            "per_horizon_wall_s": {hn: horizons_summary[hn]["eval_wall_s"] for hn in selected_horizons},
        }

    fsl_path = out_dir / "factor_screen_ledger_xshe_rclock.json"
    if fsl_path.exists():
        fsl_path.unlink()
    raw_spec_doc = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    fsl_batch_id = str(raw_spec_doc.get("parallel_factor_track_id") or "factor_screen_wenjie_rclock_l2_batch1")
    fsl = FactorScreenLedger(fsl_path, market="XSHE")
    fsl_doc = fsl.record_batch(fsl_batch_id, factor_batch_report)
    (out_dir / "xshe_orthogonal_factor_batch.json").write_bytes(_encode_json(factor_batch_report))

    # 7. 诚实递增深市 TrialLedger (4 -> 5, scope_expanded=True, metric_aggregation="daily_total")
    assert primary_cmp_s3 is not None
    tl_path = out_dir / "trial_ledger_xshe.json"
    if tl_path.exists():
        tl_path.unlink()
    tl = TrialLedger(tl_path, market="XSHE", initial_inherited_trials=4)
    tl_entry = tl.record_wave(
        wave_id=spec.wave_id or "track_b_wenjie_dual_snap_v2_and_cutoff_l2_v1",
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
        "peak_rss_gib": _peak_rss_gib(),
        "horizons": horizons_summary,
    }
    assert_zero_security_codes(out_report)
    (out_dir / "xshe_paired_delta_attribution.json").write_bytes(_encode_json(out_report))
    return out_report


def _read_dev_sealed_or_truncate_parquet(
    cat: DevSealedCatalog,
    raw: bytes,
    *,
    source_path: str,
    source_sha256: str | None,
    sealed_cache_dir: Path,
    date_col: str = "date",
) -> tuple[pa.Table, dict[str, Any] | None]:
    """严格经 DevSealedCatalog 读取对象；若为含 > 2025-09-30 元数据的跨期整表（如 sse-2025.parquet），
    调用冻结 dev_catalog.materialize_truncated_parquet_slice 在 Arrow I/O 层一次性物理截断为只读 <=2025-09-30 切片后回读。
    """
    try:
        tbl = cat.read_parquet_bytes(
            raw,
            has_verified_partition_bound=False,
            source_label=source_path,
            date_col=date_col,
        )
        return tbl, None
    except CatalogBoundaryError:
        src_sha = str(source_sha256 or sha256(raw).hexdigest())
        sealed_cache_dir.mkdir(parents=True, exist_ok=True)
        sealed_path = sealed_cache_dir / f"sse_plus_{src_sha[:16]}_le_{DEV_MAX_DATE}.parquet"
        if not sealed_path.is_file():
            meta = materialize_truncated_parquet_slice(
                raw,
                source_sha256=src_sha,
                out_path=sealed_path,
                date_col=date_col,
                max_date=DEV_MAX_DATE,
            )
            trunc_sha = str(meta["sha256"])
            trunc_rows = int(meta["rows"])
        else:
            trunc_sha = file_sha256(sealed_path)
            trunc_rows = -1
        tbl = cat.read_parquet(sealed_path, date_col=date_col)
        if trunc_rows < 0:
            trunc_rows = int(tbl.num_rows)
        return tbl, {
            "file_name": Path(source_path).name,
            "source_sha256": src_sha,
            "truncated_sha256": trunc_sha,
            "truncated_rows": trunc_rows,
            "max_date": DEV_MAX_DATE,
        }


def _load_wenjie_signed_sse_plus_stock_cols(
    store: PayloadNativeS3,
    days: Sequence[str],
    code_to_j: Mapping[str, int],
    *,
    sealed_cache_dir: Path,
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """从 wenjie 本桶签收对象经 DevSealedCatalog 物理截断 (<= 2025-09-30) 加载 SSE+ 股票级扩展列。
    wangly 独有对象绝不伪造填零，仅诚实记录缺口。
    """
    from szse344_d24_inventory import metadata, signed_sources

    reader = make_wenjie_s3_byte_reader(store)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE, byte_reader=reader)
    inv = metadata()
    srcs = signed_sources(inv, include_test=False, market="sse")
    wenjie_vids = sorted([k for k, v in srcs.items() if v.get("owner") == "wenjie"])
    wangly_vids = sorted([k for k, v in srcs.items() if v.get("owner") == "wangly"])

    # 按物理文件去重读取 wenjie 桶内对象（避免重复下载同一 parquet）
    obj_cache: dict[str, pd.DataFrame] = {}
    trunc_records: list[dict[str, Any]] = []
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
                tbl, trunc_info = _read_dev_sealed_or_truncate_parquet(
                    cat,
                    raw,
                    source_path=op,
                    source_sha256=o.get("sha256"),
                    sealed_cache_dir=sealed_cache_dir,
                    date_col="date",
                )
                if trunc_info is not None:
                    trunc_records.append(trunc_info)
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
        "physically_truncated_cross_period_slices": trunc_records,
    }
    return col_mats, audit


def run_xshg_0sql_eval_v2(
    *,
    book_json_path: Path,
    out_dir: Path,
    max_horizon_workers: int = 1,
    max_fold_workers: int = 8,
    horizons_subset: Sequence[str] | None = None,
    benchmark_only: bool = False,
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

    pa.set_cpu_count(2)
    pa.set_io_thread_count(2)
    tl_s3 = _ThreadLocalWenjieS3("wenjie")
    byte_reader = tl_s3.make_byte_reader()
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE, byte_reader=byte_reader)
    ref_by_dc, barra_t1_by_dc, ind_list = _load_daily_ref_and_barra(store, days, "XSHG")
    ind_to_id = {ind: i for i, ind in enumerate(ind_list)}

    def _read_xshg_day(d: str) -> tuple[str, pa.Table]:
        raw = tl_s3.get(f"{XSHG_SEALED_PREFIX}{d}.parquet")
        if raw is None:
            raise FileNotFoundError(f"原沪市封存缺失 {d}")
        return d, read_xshg_v1_parquet_bytes(cat, raw, day=d)

    n_slots = len(XSHG_V1_CUTOFFS_NS)
    xshg_base_snap_cols = tuple(c for c in XSHG_V1_SNAP_COLS if not c.startswith("snap_cancel_asym_"))
    tmp_code_to_id: dict[str, int] = {}
    tmp_codes: list[str] = []

    def _intern_xshg_unique_codes(u_strs: Sequence[str]) -> np.ndarray:
        out_c = np.empty(len(u_strs), dtype=np.int32)
        for i_c, cs in enumerate(u_strs):
            cid = tmp_code_to_id.get(cs)
            if cid is None:
                cid = len(tmp_codes)
                tmp_code_to_id[cs] = cid
                tmp_codes.append(cs)
            out_c[i_c] = cid
        return out_c

    chunks: list[dict[str, np.ndarray]] = []
    day_grid_meta: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
    batch_days = 24
    with ThreadPoolExecutor(max_workers=8) as pool:
        for b_lo in range(0, n_days, batch_days):
            b_days = days[b_lo:min(n_days, b_lo + batch_days)]
            for offset_d, (d, tbl) in enumerate(pool.map(_read_xshg_day, b_days)):
                t_d = b_lo + offset_d
                codes_1_raw = tbl.column("code").to_numpy(zero_copy_only=False)
                u1_raw, inv1 = np.unique(codes_1_raw, return_inverse=True)
                u1_strs = [str(x) for x in u1_raw.tolist()]
                u1_cids = _intern_xshg_unique_codes(u1_strs)
                c_ids = u1_cids[inv1]

                trig = _pa_col(tbl, "trigger_kind", np.uint8)
                slot = _pa_col(tbl, "slot_id", np.uint8)
                dec_ns = _pa_col(tbl, "decision_at_ns", np.int64)
                avail_ns = _pa_col(tbl, "max_feature_available_at_ns", np.int64)
                board = _pa_col(tbl, "market_board", np.uint8)
                s_flags = _pa_col(tbl, "state_flags", np.uint8)
                ex_flags = _pa_col(tbl, "exit_lock_flags", np.uint16)
                pre_b1 = _pa_col(tbl, "pre_bid1", np.float32)
                pre_a1 = _pa_col(tbl, "pre_ask1", np.float32)
                t3m = _pa_col(tbl, "turnover_3m_rmb", np.float32)
                is_g = trig == 0

                g_idx = np.flatnonzero(is_g)
                day_grid_meta.append((
                    c_ids[g_idx].copy(),
                    slot[g_idx].copy(),
                    pre_b1[g_idx].copy(),
                    pre_a1[g_idx].copy(),
                    _pa_col(tbl, "close_1456_bid1", np.float32)[g_idx].copy(),
                    _pa_col(tbl, "close_1456_ask1", np.float32)[g_idx].copy(),
                    ((s_flags & V1_FLAG_L1_HALTED) != 0)[g_idx].copy(),
                    t3m[g_idx].copy(),
                ))

                u1_barra = np.full((len(u1_strs), len(BARRA_STYLE_COLS)), np.nan, dtype=np.float32)
                for i_u, cs in enumerate(u1_strs):
                    bv = barra_t1_by_dc.get((d, cs))
                    if bv is not None:
                        u1_barra[i_u] = bv
                barra_row = u1_barra[inv1]

                u1_ind = np.array([ind_to_id.get(ref_by_dc.get((d, cs), {}).get("industry", "OTHER"), 0) for cs in u1_strs], dtype=np.int16)
                u1_log_mc = np.array([math.log1p(max(0.0, ref_by_dc.get((d, cs), {}).get("total_turnover", 0.0))) for cs in u1_strs], dtype=np.float32)
                ind_arr = u1_ind[inv1]
                log_mc = u1_log_mc[inv1]

                base_snap_mat = np.column_stack([_pa_col(tbl, c, np.float32) for c in xshg_base_snap_cols])
                ch: dict[str, np.ndarray] = {
                    "day_idx": np.full(len(c_ids), t_d, dtype=np.int16),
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
                    "entry_1m_vwap": _pa_col(tbl, "entry_1m_vwap", np.float32),
                    "entry_1m_volume": _pa_col(tbl, "entry_1m_volume", np.float32),
                    "ind_id": ind_arr,
                    "log_mcap": log_mc,
                    "base_snap_X": base_snap_mat,
                    "barra_row": barra_row,
                }
                for h_name in XSHG_V1_HORIZON_NAMES:
                    for suf in ("bid1", "ask1", "vwap_1m", "vol_1m"):
                        ch[f"exit_{h_name}_{suf}"] = _pa_col(tbl, f"exit_{h_name}_{suf}", np.float32)
                chunks.append(ch)
    barra_t1_by_dc.clear()

    all_codes = sorted(tmp_codes)
    code_to_j = {c: i for i, c in enumerate(all_codes)}
    n_codes = len(all_codes)
    code_remap = np.array([code_to_j[c] for c in tmp_codes], dtype=np.int32)
    cum_adj, terminal_mark = _compute_cum_adj_matrix(days, all_codes, ref_by_dc)
    ref_by_dc.clear()

    # 加载 SSE340 日前验分 + wenjie 本桶签收 SSE+ 股票级扩展列（严格物理截断 <= 2025-09-30，零 SQL）
    sse340_by_day, _ = load_sse340_dev_factor_cube(cat, byte_reader, days, all_codes)
    sse_plus_cache_dir = Path(out_dir).resolve().parent / "_sealed_sse_plus_dev_slices"
    sse_plus_mats, sse_plus_audit = _load_wenjie_signed_sse_plus_stock_cols(
        store, days, code_to_j, sealed_cache_dir=sse_plus_cache_dir
    )
    sse_plus_names = sorted(sse_plus_mats)

    # 重映射 code_id 并原位注入 SSE340 先验与 SSE+ 扩展列
    for t_d, d in enumerate(days):
        ch = chunks[t_d]
        c_ids = code_remap[ch["code_id"]]
        ch["code_id"] = c_ids
        dec_ns_d = ch["decision_at_ns"]
        after_093505 = dec_ns_d >= SSE340_ARM1B_AVAILABLE_AT_NS
        ch["avail_ns"] = np.where(after_093505, np.maximum(ch["avail_ns"], SSE340_ARM1B_AVAILABLE_AT_NS), ch["avail_ns"])

        sse_cids, sse_mat = sse340_by_day[d]
        sse_proxy = np.zeros(n_codes, dtype=np.float64)
        if len(sse_cids):
            sse_proxy[sse_cids] = np.nan_to_num(np.nanmean(sse_mat[:, :16].astype(np.float64), axis=1), nan=0.0)
        sse_decayed = compute_decayed_sse340_prior(dec_ns_d, sse_proxy[c_ids], available_at_ns=SSE340_ARM1B_AVAILABLE_AT_NS).astype(np.float32)
        ch["base_X"] = np.column_stack([ch.pop("base_snap_X"), sse_decayed])

        sse_plus_row = np.full((len(c_ids), len(sse_plus_names)), np.nan, dtype=np.float32)
        for j_sp, sp_name in enumerate(sse_plus_names):
            vals = sse_plus_mats[sp_name][t_d, c_ids]
            sse_plus_row[:, j_sp] = np.where(after_093505, vals, np.nan)
        ch["cand_raw_X"] = np.hstack([sse_plus_row, ch.pop("barra_row")])
    sse340_by_day.clear()
    sse_plus_mats.clear()

    ckpt_times_ns = np.array([*XSHG_V1_CUTOFFS_NS, PM_EXIT_SESS_NS], dtype=np.int64)
    n_ckpts = len(ckpt_times_ns)
    ckpt_bid1 = np.zeros((n_days, n_ckpts, n_codes), dtype=np.float64)
    ckpt_ask1 = np.zeros((n_days, n_ckpts, n_codes), dtype=np.float64)
    ckpt_halted = np.ones((n_days, n_codes), dtype=bool)
    turn3m_grid = np.full((n_days, n_slots, n_codes), np.nan, dtype=np.float64)
    prior20_turn3m = np.full((n_days, n_slots, n_codes), 500_000.0, dtype=np.float64)

    for t_d, (gc_tmp, gs, gb1, ga1, g1456b, g1456a, ghalt, gt3m) in enumerate(day_grid_meta):
        g_cid = code_remap[gc_tmp]
        ckpt_bid1[t_d, gs, g_cid] = gb1
        ckpt_ask1[t_d, gs, g_cid] = ga1
        ckpt_bid1[t_d, n_ckpts - 1, g_cid] = g1456b
        ckpt_ask1[t_d, n_ckpts - 1, g_cid] = g1456a
        ckpt_halted[t_d, g_cid] = ghalt
        turn3m_grid[t_d, gs, g_cid] = np.where(np.isfinite(gt3m), gt3m, np.nan)
    day_grid_meta.clear()

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        for t_d in range(1, n_days):
            lo = max(0, t_d - 20)
            med = np.nanmedian(turn3m_grid[lo:t_d], axis=0)
            prior20_turn3m[t_d] = np.where(np.isfinite(med) & (med > 0.0), med, 500_000.0)
    del turn3m_grid

    chunk_keys = list(chunks[0].keys())
    data: dict[str, np.ndarray] = {}
    for k in chunk_keys:
        data[k] = np.concatenate([ch.pop(k) for ch in chunks], axis=0)
    del chunks
    gc.collect()
    t_load_s = time.monotonic() - t_start
    print(f"[XSHG Load] 425d compact arrays built in {t_load_s:.1f}s (rows={len(data['day_idx'])}, rss_peak={_peak_rss_gib():.2f}GiB)", flush=True)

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
    base_valid_mask = book_valid & (~halted_f) & (~st_f)
    prior_liq = prior20_turn3m[day_idx, slot_id, code_id]
    del prior20_turn3m
    oof_day_start = day_to_idx[oof_dates[0]]
    oof_mask = day_idx >= oof_day_start

    f5_tables = build_f5_forward_checkpoint_tables(
        days, ckpt_times_ns, ckpt_bid1, ckpt_ask1, ckpt_halted, cum_adj, terminal_mark
    )
    section_map, grid_by_slot = _build_market_section_indices(
        day_idx=day_idx, slot_id=slot_id, is_grid=is_grid, n_days=n_days, n_slots=n_slots,
    )
    grid_day_all_rows, grid_day_slot_rows = _build_grid_valid_day_sections(
        day_idx=day_idx, slot_id=slot_id, base_grid_valid=(is_grid & base_valid_mask), n_days=n_days, n_slots=n_slots,
    )

    oof_months = sorted({d[:7] for d in oof_dates})
    month_first_day_idx = {ym: day_to_idx[min(d for d in oof_dates if d[:7] == ym)] for ym in oof_months}
    max_fd_idx = max(month_first_day_idx.values())
    ym_to_id = {ym: i for i, ym in enumerate(oof_months)}
    day_ym_id = np.array([ym_to_id.get(d[:7], -1) for d in days], dtype=np.int16)
    row_ym_id = day_ym_id[day_idx]
    sec_code_all = (day_idx.astype(np.int32) * 32 + slot_id.astype(np.int32))

    spread_bp = data["base_X"][:, xshg_base_snap_cols.index("snap_spread_bp")].astype(np.float64)
    dist_up_bp = data["base_X"][:, xshg_base_snap_cols.index("dist_to_limit_up_bp")].astype(np.float64)
    dist_dn_bp = data["base_X"][:, xshg_base_snap_cols.index("dist_to_limit_down_bp")].astype(np.float64)
    half_tick_bp = 50.0 / np.maximum(np.where(np.isfinite(pre_mid), pre_mid, 10.0), 0.1)
    eff_half_spread_bp = np.maximum(0.5 * np.nan_to_num(spread_bp, nan=100.0), half_tick_bp)
    board_is_star = (data["market_board"] == 1).astype(np.float32)
    max_spread_cap = np.where(data["market_board"] == 1, 55.0, 35.0)
    eligible_gate_base = base_valid_mask & np.isfinite(spread_bp) & (spread_bp <= max_spread_cap)
    elig_oof_idx = np.flatnonzero(oof_mask & eligible_gate_base)
    sec_code_elig = sec_code_all[elig_oof_idx]
    sec_code_elig_obj = sec_code_elig.astype(object)
    eff_half_spread_elig = eff_half_spread_bp[elig_oof_idx]
    e_in_b_lock = (data["state_flags"] & V1_FLAG_ENTRY_1M_BUY_LOCKED) != 0
    e_in_s_lock = (data["state_flags"] & V1_FLAG_ENTRY_1M_SELL_LOCKED) != 0
    min_dist_lim_bp = np.minimum(
        np.nan_to_num(dist_up_bp, nan=NO_LIMIT_DIST_BP),
        np.nan_to_num(dist_dn_bp, nan=NO_LIMIT_DIST_BP),
    )

    cand_names_xshg = tuple([*sse_plus_names, *[f"barra_t1_{c}" for c in BARRA_STYLE_COLS],
                             "min_tick_spread_burden_ratio", "signed_dist_to_adverse_limit_vol_units"])
    cand_name_to_idx = {c: i for i, c in enumerate(cand_names_xshg)}
    haz_base_idx = tuple(
        xshg_base_snap_cols.index(c)
        for c in ("dist_to_limit_up_bp", "dist_to_limit_down_bp", "ret_from_open_bp",
                  "snap_l1_imb", "snap_l10_imb", "snap_flow_signed_60s", "snap_spread_bp")
    )
    fold_te_indices: dict[str, np.ndarray] = {
        ym: np.flatnonzero((row_ym_id == ym_to_id[ym]) & base_valid_mask)
        for ym in oof_months
    }
    fold_fds_sorted = sorted(month_first_day_idx.values())
    month_first_day_pairs = [(ym_to_id[ym], month_first_day_idx[ym]) for ym in oof_months]
    fold_bucket_indices: list[np.ndarray] = []
    prev_fd = -1
    for fd in fold_fds_sorted:
        b_mask = (day_idx < fd) & base_valid_mask if prev_fd < 0 else (day_idx >= prev_fd) & (day_idx < fd) & base_valid_mask
        fold_bucket_indices.append(np.flatnonzero(b_mask))
        prev_fd = fd

    base_X = data["base_X"]
    cand_raw_X = data["cand_raw_X"]
    n_cand_raw = cand_raw_X.shape[1]
    static_aux_X = np.hstack([cand_raw_X, board_is_star[:, None]])

    t_sc0 = time.monotonic()
    base_ms_cache = _MonthlyBucketMedSdCache(base_X, fold_bucket_indices, n_workers=12)
    static_aux_ms_cache = _MonthlyBucketMedSdCache(static_aux_X, fold_bucket_indices, n_workers=12)
    t_static_cache_s = time.monotonic() - t_sc0
    print(
        f"[XSHG Prebuild] static exact med/sd cache built in {t_static_cache_s:.1f}s "
        f"(cols={base_X.shape[1]}+{static_aux_X.shape[1]}, rss_peak={_peak_rss_gib():.2f}GiB)",
        flush=True,
    )

    selected_horizons = tuple(XSHG_V1_HORIZON_NAMES) if horizons_subset is None else tuple(horizons_subset)
    horizon_pairs = [(XSHG_V1_HORIZON_NAMES.index(h), h) for h in selected_horizons]
    eff_workers = max(1, min(int(max_horizon_workers), len(horizon_pairs)))

    def _eval_one_xshg_horizon(h_pair: tuple[int, str]) -> dict[str, Any]:
        h_i, h_name = h_pair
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
        buy_imm_ok = (ex_b1 > 0.0) & np.isfinite(ex_b1)
        sell_imm_ok = (ex_a1 > 0.0) & np.isfinite(ex_a1)
        ex_1m_no_vol = ~(np.isfinite(ex_vol) & (ex_vol > 0.0) & np.isfinite(ex_vwap) & (ex_vwap > 0.0))
        need_f5_b = (~buy_imm_ok) | ex_1m_buy_lock | ex_1m_no_vol
        need_f5_s = (~sell_imm_ok) | ex_1m_sell_lock | ex_1m_no_vol

        t_f50 = time.monotonic()
        with ThreadPoolExecutor(max_workers=2) as f5_pool:
            fut_b = f5_pool.submit(
                _lookup_f5_settlement_sparse,
                f5_tables, side_tag="buy", need_mask=need_f5_b,
                day_idx=day_idx, t_exit_ns=t_exit_ns, code_id=code_id,
                default_px=np.where(buy_imm_ok, ex_b1, pre_mid),
                ckpt_times_ns=ckpt_times_ns, cum_adj=cum_adj, terminal_mark_unadj=terminal_mark,
            )
            fut_s = f5_pool.submit(
                _lookup_f5_settlement_sparse,
                f5_tables, side_tag="sell", need_mask=need_f5_s,
                day_idx=day_idx, t_exit_ns=t_exit_ns, code_id=code_id,
                default_px=np.where(sell_imm_ok, ex_a1, pre_mid),
                ckpt_times_ns=ckpt_times_ns, cum_adj=cum_adj, terminal_mark_unadj=terminal_mark,
            )
            f5_b_day, f5_b_clk, f5_b_clean, f5_b_exec = fut_b.result()
            f5_s_day, f5_s_clk, f5_s_clean, f5_s_exec = fut_s.result()
        t_f5_s = time.monotonic() - t_f50

        buy_clean_px = np.where(ex_both_ok, ex_mid, np.where(buy_imm_ok, ex_b1, f5_b_clean))
        buy_gross_bp = np.where(np.isfinite(pre_mid) & (pre_mid > 0.0) & np.isfinite(buy_clean_px) & (buy_clean_px > 0.0),
                                (buy_clean_px / pre_mid - 1.0) * 1e4, 0.0)
        buy_mat_day = np.where(buy_imm_ok, day_idx, f5_b_day).astype(np.int32)
        buy_f5_def = (~buy_imm_ok) | ex_1m_buy_lock

        sell_clean_px = np.where(ex_both_ok, ex_mid, np.where(sell_imm_ok, ex_a1, f5_s_clean))
        sell_gross_bp = np.where(np.isfinite(pre_mid) & (pre_mid > 0.0) & np.isfinite(sell_clean_px) & (sell_clean_px > 0.0),
                                 (pre_mid / sell_clean_px - 1.0) * 1e4, 0.0)
        sell_mat_day = np.where(sell_imm_ok, day_idx, f5_s_day).astype(np.int32)
        sell_f5_def = (~sell_imm_ok) | ex_1m_sell_lock

        mat_day_both = np.maximum(buy_mat_day, sell_mat_day)
        t_cr0 = time.monotonic()
        resid_bp, _, y_std = compute_fast_clean_residuals(
            day_idx=day_idx, slot_id=slot_id, is_grid=is_grid,
            gross_clean_bp=buy_gross_bp, maturity_day_idx=mat_day_both,
            industry_id=data["ind_id"], log_mcap=data["log_mcap"],
            n_days=n_days, n_slots=n_slots,
            precomputed_sections=section_map,
        )
        t_cr_s = time.monotonic() - t_cr0

        t_sv0 = time.monotonic()
        stock_vol_bp = compute_fast_stock_ex_ante_vol_bp(
            day_idx=day_idx, code_id=code_id, slot_id=slot_id, is_grid=is_grid,
            gross_clean_bp=buy_gross_bp, maturity_day_idx=mat_day_both,
            n_days=n_days, n_codes=n_codes, n_slots=n_slots,
            precomputed_grid_by_slot=grid_by_slot,
        )
        t_sv_s = time.monotonic() - t_sv0

        tick_burden = (half_tick_bp / np.maximum(stock_vol_bp, 3.0)).astype(np.float32)
        signed_lim_vol = (min_dist_lim_bp / np.maximum(stock_vol_bp, 3.0)).astype(np.float32)
        cand_X = np.hstack([cand_raw_X, np.column_stack([tick_burden, signed_lim_vol])])
        haz_extra_X = np.column_stack([tick_burden, signed_lim_vol, board_is_star])

        t_adm0 = time.monotonic()
        adm_index = PrecomputedFoldAdmissionIndex(
            day_all_rows=grid_day_all_rows,
            day_slot_rows=grid_day_slot_rows,
            mat_day_both=mat_day_both,
            base_X=base_X,
            cand_X=cand_X,
            cand_names=cand_names_xshg,
            y_resid=resid_bp,
            train_days_str=days,
            fold_first_day_indices=fold_fds_sorted,
            n_workers=10,
        )
        t_adm_pre_s = time.monotonic() - t_adm0

        t_ms0 = time.monotonic()
        excl_by_fold = [
            np.flatnonzero((day_idx < fd) & base_valid_mask & (mat_day_both >= fd))
            for fd in fold_fds_sorted
        ]
        dyn_2_X = np.column_stack([tick_burden, signed_lim_vol])
        med_b_all, sd_b_all = base_ms_cache.query_by_excl(base_X, excl_by_fold, n_workers=12)
        med_sa, sd_sa = static_aux_ms_cache.query_by_excl(static_aux_X, excl_by_fold, n_workers=12)
        med_dyn, sd_dyn = _precompute_exact_med_sd_by_fold(dyn_2_X, fold_bucket_indices, excl_by_fold, n_workers=2)
        med_c_all = np.hstack([med_sa[:, :n_cand_raw], med_dyn])
        sd_c_all = np.hstack([sd_sa[:, :n_cand_raw], sd_dyn])
        med_hx_all = np.column_stack([med_dyn[:, 0], med_dyn[:, 1], med_sa[:, n_cand_raw]])
        sd_hx_all = np.column_stack([sd_dyn[:, 0], sd_dyn[:, 1], sd_sa[:, n_cand_raw]])
        del dyn_2_X, med_sa, sd_sa, med_dyn, sd_dyn
        t_med_pre_s = time.monotonic() - t_ms0
        print(
            f"[XSHG Stage h={h_name}] f5={t_f5_s:.1f}s cr={t_cr_s:.1f}s sv={t_sv_s:.1f}s "
            f"adm_pre={t_adm_pre_s:.1f}s med_sd_pre={t_med_pre_s:.1f}s "
            f"(static={adm_index.static_sections_computed}, dyn={adm_index.dynamic_sections_computed}, "
            f"open_filtered={adm_index.open_rows_filtered}, rss_peak={_peak_rss_gib():.2f}GiB)",
            flush=True,
        )

        pred_s0 = np.zeros(len(day_idx), dtype=np.float64)
        pred_s1 = np.zeros(len(day_idx), dtype=np.float64)
        pl0_b = np.zeros(len(day_idx), dtype=np.float64)
        pl0_s = np.zeros(len(day_idx), dtype=np.float64)
        pl1_b = np.zeros(len(day_idx), dtype=np.float64)
        pl1_s = np.zeros(len(day_idx), dtype=np.float64)
        loss_b_arr = np.zeros(len(day_idx), dtype=np.float64)
        loss_s_arr = np.zeros(len(day_idx), dtype=np.float64)

        fold_jobs: list[tuple[int, str, int, np.ndarray, np.ndarray, list[int], dict[str, Any]]] = []
        for k_f, ym in enumerate(oof_months):
            fd = month_first_day_idx[ym]
            te_idx = fold_te_indices[ym]
            tr_mask_full = (day_idx < fd) & base_valid_mask
            tr_idx = np.flatnonzero(tr_mask_full & (mat_day_both < fd))
            if len(te_idx) == 0 or len(tr_idx) < 500:
                continue
            adm_cols, adm_detail = adm_index.admit_fold(fd)
            adm_idx = [cand_name_to_idx[c] for c in adm_cols]
            audit_entry = {
                "fold_month": ym,
                "first_day_k": days[fd],
                "cross_fold_f5_truncated_rows": int(len(excl_by_fold[k_f])),
                **adm_detail,
            }
            fold_jobs.append((k_f, ym, fd, tr_idx, te_idx, adm_idx, audit_entry))
        fold_audit_h = [job[6] for job in fold_jobs]
        del adm_index

        def _run_one_xshg_fold(job: tuple[int, str, int, np.ndarray, np.ndarray, list[int], dict[str, Any]]) -> dict[str, float]:
            k_f, _, _, tr_idx, te_idx, adm_idx, _ = job
            lt: dict[str, float] = {"med_sd": 0.0, "ridge": 0.0, "tree": 0.0, "hazard": 0.0}
            p0, p1, p0b, p0s, p1b, p1s, lb, ls = _fit_predict_fold_models_fast(
                base_X=base_X,
                cand_X=cand_X,
                haz_extra_X=haz_extra_X,
                haz_base_idx=haz_base_idx,
                adm_idx=adm_idx,
                tr_idx=tr_idx,
                te_idx=te_idx,
                y_std=y_std,
                buy_f5_def=buy_f5_def,
                sell_f5_def=sell_f5_def,
                buy_gross_bp=buy_gross_bp,
                sell_gross_bp=sell_gross_bp,
                precomputed_med_sd=(med_b_all[k_f], sd_b_all[k_f], med_c_all[k_f], sd_c_all[k_f], med_hx_all[k_f], sd_hx_all[k_f]),
                timings=lt,
            )
            pred_s0[te_idx] = p0
            pred_s1[te_idx] = p1
            pl0_b[te_idx], pl0_s[te_idx] = p0b, p0s
            pl1_b[te_idx], pl1_s[te_idx] = p1b, p1s
            loss_b_arr[te_idx], loss_s_arr[te_idx] = lb, ls
            return lt

        t_fit0 = time.monotonic()
        eff_fw = max(1, min(int(max_fold_workers), len(fold_jobs))) if fold_jobs else 1
        if eff_fw == 1:
            fold_t_list = [_run_one_xshg_fold(j) for j in fold_jobs]
        else:
            with ThreadPoolExecutor(max_workers=eff_fw) as f_pool:
                fold_t_list = list(f_pool.map(_run_one_xshg_fold, fold_jobs))
        t_fit_s = time.monotonic() - t_fit0
        fit_timings = {
            k: sum(d[k] for d in fold_t_list)
            for k in ("med_sd", "ridge", "tree", "hazard")
        }
        del cand_X, haz_extra_X, fold_jobs, excl_by_fold
        print(
            f"[XSHG Stage h={h_name}] 15-fold wall={t_fit_s:.1f}s (workers={eff_fw}, "
            f"cpu_sum: ridge={fit_timings['ridge']:.1f}s tree={fit_timings['tree']:.1f}s hazard={fit_timings['hazard']:.1f}s, "
            f"rss_peak={_peak_rss_gib():.2f}GiB)",
            flush=True,
        )

        t_pava0 = time.monotonic()
        with ThreadPoolExecutor(max_workers=2) as pv_arm_pool:
            fut_p0 = pv_arm_pool.submit(
                _monthly_fold_pava_calibrate_stream,
                day_idx=day_idx, row_ym_id=row_ym_id, month_first_day_pairs=month_first_day_pairs,
                maturity_day_idx=mat_day_both, is_grid=is_grid,
                raw_score=pred_s0, y_std=y_std, oof_mask=oof_mask,
            )
            fut_p1 = pv_arm_pool.submit(
                _monthly_fold_pava_calibrate_stream,
                day_idx=day_idx, row_ym_id=row_ym_id, month_first_day_pairs=month_first_day_pairs,
                maturity_day_idx=mat_day_both, is_grid=is_grid,
                raw_score=pred_s1, y_std=y_std, oof_mask=oof_mask,
            )
            cal_s0 = fut_p0.result()
            cal_s1 = fut_p1.result()
        t_pava_s = time.monotonic() - t_pava0

        stock_vol_elig = stock_vol_bp[elig_oof_idx]
        loss_b_elig = loss_b_arr[elig_oof_idx]
        loss_s_elig = loss_s_arr[elig_oof_idx]

        def _build_xshg_events(cal_z: np.ndarray, pl_b: np.ndarray, pl_s: np.ndarray) -> list[SignalEvent]:
            if len(elig_oof_idx) == 0:
                return []
            cz = cal_z[elig_oof_idx]
            cand_pos = np.flatnonzero((np.abs(cz) * stock_vol_elig) > FEE_BP)
            if len(cand_pos) == 0:
                return []
            cz_c = cz[cand_pos]
            vol_c = stock_vol_elig[cand_pos]
            sec_c = sec_code_elig_obj[cand_pos]
            hs_c = eff_half_spread_elig[cand_pos]
            c_rows = elig_oof_idx[cand_pos]
            e_buy = restore_stock_net_edge_bp(
                cz_c, vol_c, sec_c,
                fee_bp=FEE_BP, half_spread_bp=hs_c,
                lock_prob=pl_b[c_rows], lock_cond_loss_bp=loss_b_elig[cand_pos],
            )
            e_sell = restore_stock_net_edge_bp(
                -cz_c, vol_c, sec_c,
                fee_bp=FEE_BP, half_spread_bp=hs_c,
                lock_prob=pl_s[c_rows], lock_cond_loss_bp=loss_s_elig[cand_pos],
            )
            best_edge = np.maximum(e_buy, e_sell)
            pick = best_edge > 0.0
            sel = c_rows[pick]
            if len(sel) == 0:
                return []
            side_is_buy_l = (e_buy[pick] >= e_sell[pick]).tolist()
            sel_edge_l = best_edge[pick].tolist()

            d_l = day_idx[sel].tolist()
            c_l = code_id[sel].tolist()
            b_l = data["market_board"][sel].tolist()
            dec_l = dec_ns[sel].tolist()
            av_l = avail_ns[sel].tolist()
            ex_ns_l = t_exit_ns[sel].tolist()
            pb1_l = pre_b1[sel].tolist()
            pa1_l = pre_a1[sel].tolist()
            pmid_l = pre_mid[sel].tolist()
            pliq_l = prior_liq[sel].tolist()
            e1v_l = data["entry_1m_vwap"][sel].tolist()
            e1vol_l = data["entry_1m_volume"][sel].tolist()
            exv_l = ex_vwap[sel].tolist()
            exvol_l = ex_vol[sel].tolist()
            exb1_l = ex_b1[sel].tolist()
            exa1_l = ex_a1[sel].tolist()
            einb_l = e_in_b_lock[sel].tolist()
            eins_l = e_in_s_lock[sel].tolist()
            ex1b_l = ex_1m_buy_lock[sel].tolist()
            ex1s_l = ex_1m_sell_lock[sel].tolist()
            f5bd_l = f5_b_day[sel].tolist()
            f5sd_l = f5_s_day[sel].tolist()
            f5bc_l = f5_b_clk[sel].tolist()
            f5sc_l = f5_s_clk[sel].tolist()
            f5be_l = f5_b_exec[sel].tolist()
            f5se_l = f5_s_exec[sel].tolist()
            tm_l = terminal_mark[day_idx[sel], code_id[sel]].tolist()

            evs: list[SignalEvent] = []
            for k_p in range(len(sel)):
                is_b = bool(side_is_buy_l[k_p])
                d_str = days[d_l[k_p]]
                c_str = all_codes[c_l[k_p]]
                b_str = BOARD_CODES_V2[b_l[k_p]]
                t_d_ns = dec_l[k_p]
                t_av_ns = av_l[k_p]
                t_ex_ns = ex_ns_l[k_p]

                f5_d_i = f5bd_l[k_p] if is_b else f5sd_l[k_p]
                f5_d_str = "open" if f5_d_i >= n_days else days[f5_d_i]
                f5_clk_i = f5bc_l[k_p] if is_b else f5sc_l[k_p]
                f5_px_val = float(f5be_l[k_p] if is_b else f5se_l[k_p])
                tm_px = float(tm_l[k_p])
                if not (math.isfinite(tm_px) and tm_px > 0.0):
                    tm_px = float(pmid_l[k_p])
                f5_px_clean = f5_px_val if (math.isfinite(f5_px_val) and f5_px_val > 0.0) else tm_px

                evs.append(SignalEvent(
                    date=d_str, code=c_str, side=("buy" if is_b else "sell"), score=float(sel_edge_l[k_p]),
                    max_feature_available_at_ns=t_av_ns,
                    decision_at_ns=t_d_ns,
                    exec_window_start_ns=t_d_ns + 1,
                    exec_window_end_ns=t_d_ns + 60 * SECOND_NS,
                    exit_decision_at_ns=t_ex_ns,
                    pre_bid1=float(pb1_l[k_p]), pre_ask1=float(pa1_l[k_p]),
                    prior_20d_3m_turnover_median_rmb=float(pliq_l[k_p]),
                    pre_halted=False, board=b_str,
                    entry_1m_vwap=float(e1v_l[k_p]),
                    entry_1m_volume=float(e1vol_l[k_p]),
                    entry_1m_locked=bool(einb_l[k_p] if is_b else eins_l[k_p]),
                    exit_1m_vwap=float(exv_l[k_p]),
                    exit_1m_volume=float(exvol_l[k_p]),
                    exit_1m_locked=bool(ex1b_l[k_p] if is_b else ex1s_l[k_p]),
                    exit_bid1=float(exb1_l[k_p]), exit_ask1=float(exa1_l[k_p]),
                    exit_halted=False,
                    adj_ratio=1.0,
                    f5_exit_price=f5_px_clean, f5_exit_date=f5_d_str, f5_exit_clock_ns=f5_clk_i,
                    delisted=False, terminal_mark_price=tm_px,
                ))
            return evs

        t_ev0 = time.monotonic()
        s0_evs = _build_xshg_events(cal_s0, pl0_b, pl0_s)
        s1_evs = _build_xshg_events(cal_s1, pl1_b, pl1_s)
        t_bld_s = time.monotonic() - t_ev0

        t_anc0 = time.monotonic()
        anc_jobs: list[tuple[Sequence[SignalEvent], str]] = [
            (s0_evs, "stage3_100k_compromise"),
            (s1_evs, "stage3_100k_compromise"),
            (s0_evs, "stage2_unit"),
            (s1_evs, "stage2_unit"),
        ]
        anc_reps = _eval_dual_anchor_jobs_parallel(
            anc_jobs,
            oof_dates=oof_dates,
            book_depth=book_depth,
            allow_fork=(eff_workers == 1),
        )
        mode_results: dict[str, Any] = {}
        primary_cmp_local: dict[str, Any] | None = None
        for m_i, p_mode in enumerate(("stage3_100k_compromise", "stage2_unit")):
            rep_s0, rep_s1 = anc_reps[2 * m_i], anc_reps[2 * m_i + 1]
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
                primary_cmp_local = cmp

        t_anc_s = time.monotonic() - t_anc0
        wall_h = time.monotonic() - t_h0
        print(
            f"[XSHG 0-SQL Eval] horizon={h_name} finished in {wall_h:.1f}s "
            f"(f5={t_f5_s:.1f}s cr={t_cr_s:.1f}s sv={t_sv_s:.1f}s adm_pre={t_adm_pre_s:.1f}s "
            f"med_sd={t_med_pre_s:.1f}s fit={t_fit_s:.1f}s pava={t_pava_s:.1f}s bld={t_bld_s:.1f}s anc={t_anc_s:.1f}s, "
            f"s0={len(s0_evs)}, s1={len(s1_evs)}, rss_peak={_peak_rss_gib():.2f}GiB)",
            flush=True,
        )
        return {
            "h_name": h_name,
            "summary": {"horizon": h_name, "eval_wall_s": wall_h, "modes": mode_results},
            "fold_audit": fold_audit_h,
            "primary_cmp": primary_cmp_local,
        }

    t_all_h0 = time.monotonic()
    if eff_workers == 1:
        h_outputs = [_eval_one_xshg_horizon(hp) for hp in horizon_pairs]
    else:
        with ThreadPoolExecutor(max_workers=eff_workers) as h_pool:
            h_outputs = list(h_pool.map(_eval_one_xshg_horizon, horizon_pairs))
    t_all_h_s = time.monotonic() - t_all_h0
    del base_ms_cache, static_aux_ms_cache, static_aux_X, sec_code_elig_obj
    gc.collect()

    horizons_summary: dict[str, Any] = {}
    fold_admission_audit_all: dict[str, Any] = {}
    primary_cmp_s3: dict[str, Any] | None = None
    for ho in h_outputs:
        hn = ho["h_name"]
        horizons_summary[hn] = ho["summary"]
        fold_admission_audit_all[hn] = ho["fold_audit"]
        if ho["primary_cmp"] is not None:
            primary_cmp_s3 = ho["primary_cmp"]
    del h_outputs

    if benchmark_only:
        return {
            "schema": "t0fp.trackb.xshg_phase3_benchmark.v1",
            "database_queries": 0,
            "load_wall_s": t_load_s + t_static_cache_s,
            "static_med_sd_cache_wall_s": t_static_cache_s,
            "horizons_evaluated": list(selected_horizons),
            "horizons_wall_s": t_all_h_s,
            "total_wall_s": time.monotonic() - t_start,
            "peak_rss_gib": _peak_rss_gib(),
            "max_horizon_workers": eff_workers,
            "per_horizon_wall_s": {hn: horizons_summary[hn]["eval_wall_s"] for hn in selected_horizons},
        }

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
        "peak_rss_gib": _peak_rss_gib(),
        "horizons": horizons_summary,
    }
    assert_zero_security_codes(out_report)
    (out_dir / "xshg_paired_delta_attribution.json").write_bytes(_encode_json(out_report))
    return out_report
