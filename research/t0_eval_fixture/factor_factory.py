"""正交新因子并行海选与尾部锁死风险评估夹具 (Parallel Orthogonal Factor & Hazard Factory)。

将「构建与筛选多源正交新因子」从重型策略撮合流水线中彻底解耦，实现零 SQL、高吞吐并行验真：
1. 因果时戳与有效覆盖率硬门禁：
   强制校验 max(feature_available_at_ns) <= decision_at_ns，禁止 NaN/Inf 静默零填充扭曲极值；
2. 多期限纯净价格衰减谱 (Alpha Decay Profile)：
   在 {1m, 3m, 5m, 15m, 30m, session_end} 等多期限无摩擦残差标签上同步测量日均横截面 RankIC、
   头尾十分组毛收益、到达半价差倍数 (BESM) 与自然半衰期分类 (fast_sub5m / medium_5m_30m / slow_session)，
   自动为下游指配匹配的成交尺与持有期；
3. 对既有因子基座的正交残差增益门禁 (Orthogonal Residual Gain)：
   在每个 (date, slot) 截面上投影剔除既有基座分数/特征簇（如 SZSE344/G2-378、SSE340/SSE+484 与基础分钟量价），
   以 N <= 308 个唯一 OOF 交易日按日聚类 HAC(lag=5) 与 Benjamini-Hochberg FDR 控制多重比较，
   分别报告全市场、腰部 80% 流动性股、买侧头部与卖侧头部的正交净增量；
4. 涨跌停锁死尾部排雷能力评估 (Limit-Lock Hazard Discrimination)：
   专门针对卖侧涨停逼空与买侧跌停闷杀，测量风险特征对 f5_deferred 锁死事件的日度横截面 AUC 与头部十分组锁死浓缩比；
5. 独立因子海选台账 (FactorScreenLedger -> factor_screen_ledger.json)：
   与下游策略 TrialLedger 物理分离，支持大规模新因子并行探索且诚实登记 BH-FDR 多重检验总分母。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import blake2b
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
from scipy.stats import norm, rankdata

from algobench.ml.szse344_comparison_metrics import paired_hac

from .dev_catalog import DEV_MAX_DATE, assert_zero_security_codes
from .eval_kernel import (
    CausalLeakageError,
    HAC_DEFAULT_LAG,
    _as_int64_timestamps,
    eval_kernel_sha256,
    paired_daily_hac,
    summarize_daily_series,
)
from .execution import dev
from .gates import OOF


FAST_HORIZON_MAX_MINUTES = 5.0
MEDIUM_HORIZON_MAX_MINUTES = 30.0

HORIZON_APPROX_MINUTES: dict[str, float] = {
    "15s": 0.25,
    "30s": 0.50,
    "1m": 1.0,
    "2m": 2.0,
    "3m": 3.0,
    "5m": 5.0,
    "10m": 10.0,
    "15m": 15.0,
    "30m": 30.0,
    "60m": 60.0,
    "session_end": 90.0,
    "11:29": 90.0,
    "14:56": 120.0,
}


def benjamini_hochberg_fdr(p_values: Sequence[float] | np.ndarray) -> np.ndarray:
    """计算一组双侧 p 值的 Benjamini-Hochberg FDR 调整后 q 值（单调保序，夹紧于 [0, 1]）。"""
    p = np.asarray(p_values, dtype=np.float64)
    m = len(p)
    if m == 0:
        return np.zeros(0, dtype=np.float64)
    safe_p = np.where(np.isfinite(p), np.clip(p, 0.0, 1.0), 1.0)
    order = np.argsort(safe_p)
    ranked = safe_p[order]
    ranks = np.arange(1, m + 1, dtype=np.float64)
    q_sorted = ranked * float(m) / ranks
    q_sorted = np.minimum.accumulate(q_sorted[::-1])[::-1]
    q_sorted = np.clip(q_sorted, 0.0, 1.0)
    out = np.empty(m, dtype=np.float64)
    out[order] = q_sorted
    return out


def _spearman_corr_1d(x: np.ndarray, y: np.ndarray) -> float:
    if len(x) < 5:
        return np.nan
    rx = rankdata(x, method="average")
    ry = rankdata(y, method="average")
    sx = float(np.std(rx))
    sy = float(np.std(ry))
    if sx <= 1e-12 or sy <= 1e-12:
        return 0.0
    return float(np.corrcoef(rx, ry)[0, 1])


def _binary_auc_1d(score: np.ndarray, label_bool: np.ndarray) -> float:
    """用 Mann-Whitney U 秩统计量 O(N log N) 精确计算二分类 ROC-AUC。"""
    pos = label_bool.astype(bool)
    n_pos = int(pos.sum())
    n_neg = int(len(pos) - n_pos)
    if n_pos == 0 or n_neg == 0:
        return np.nan
    ranks = rankdata(score, method="average")
    u_stat = float(ranks[pos].sum()) - n_pos * (n_pos + 1) * 0.5
    return float(u_stat / (n_pos * n_neg))


def _build_orthogonal_basis(base_mat: np.ndarray | None, n_rows: int) -> np.ndarray | None:
    """对单截面既有基座矩阵构造列正交左奇异基 Q，供跨期限与跨候选因子零重复 SVD 投影。"""
    if base_mat is None or base_mat.size == 0:
        return None
    b = np.atleast_2d(np.asarray(base_mat, dtype=np.float64))
    if b.shape[0] != n_rows:
        b = b.T
    valid_cols: list[np.ndarray] = []
    for j in range(b.shape[1]):
        col = b[:, j]
        fin = np.isfinite(col)
        if not fin.all():
            med = float(np.median(col[fin])) if fin.any() else 0.0
            col = np.where(fin, col, med)
        std = float(np.std(col))
        if std > 1e-10:
            valid_cols.append((col - float(np.mean(col))) / std)
    if not valid_cols:
        return None
    design = np.column_stack([np.ones(n_rows, dtype=np.float64), *valid_cols])
    if n_rows <= design.shape[1] + 2:
        return None
    u_mat, s_sv, _ = np.linalg.svd(design, full_matrices=False)
    if len(s_sv) == 0 or s_sv[0] <= 0.0:
        return None
    keep = s_sv > (1e-8 * float(s_sv[0]))
    if not np.any(keep):
        return None
    return np.ascontiguousarray(u_mat[:, keep])


def _orthogonalize_section(
    f_vec: np.ndarray,
    base_mat: np.ndarray | None,
    *,
    basis_q: np.ndarray | None = None,
) -> np.ndarray:
    """在单截面有效子集上对既有基座矩阵做最小二乘正交残差化。"""
    f_clean = f_vec - float(np.mean(f_vec))
    q = basis_q if basis_q is not None else _build_orthogonal_basis(base_mat, len(f_vec))
    if q is None:
        return f_clean
    return f_clean - q @ (q.T @ f_clean)


def classify_signal_half_life(
    horizon_orth_t_stats: Mapping[str, float],
) -> tuple[str, str, str]:
    """按正交 RankIC HAC |t| 峰值所在期限自动判定因子自然生命周期与推荐成交尺。"""
    if not horizon_orth_t_stats:
        return "unclassified", "unknown", "causal_next_snap_taker"
    best_h = max(horizon_orth_t_stats, key=lambda h: abs(float(horizon_orth_t_stats[h])))
    mins = HORIZON_APPROX_MINUTES.get(best_h, 15.0)
    if mins <= FAST_HORIZON_MAX_MINUTES:
        return "fast_sub5m", best_h, "causal_next_snap_taker"
    if mins <= MEDIUM_HORIZON_MAX_MINUTES:
        return "medium_5m_30m", best_h, "causal_next_snap_taker"
    return "slow_session", best_h, "passive_vwap_or_taker"


@dataclass(frozen=True)
class OrthogonalFactorEval:
    factor_name: str
    coverage_rate: float
    natural_speed_class: str
    peak_horizon: str
    recommended_anchor: str
    by_horizon: dict[str, dict[str, Any]]
    lock_hazard_auc_mean: float | None
    lock_top_decile_lift: float | None
    fdr_q_value_peak: float | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "factor_name": self.factor_name,
            "coverage_rate": self.coverage_rate,
            "natural_speed_class": self.natural_speed_class,
            "peak_horizon": self.peak_horizon,
            "recommended_anchor": self.recommended_anchor,
            "by_horizon": self.by_horizon,
            "lock_hazard_auc_mean": self.lock_hazard_auc_mean,
            "lock_top_decile_lift": self.lock_top_decile_lift,
            "fdr_q_value_peak": self.fdr_q_value_peak,
        }
        assert_zero_security_codes(payload)
        return payload


def accumulate_orthogonal_factor_sections(
    *,
    dates: Sequence[str] | np.ndarray,
    slot_keys: Sequence[str] | np.ndarray,
    feature_available_at_ns: int | Sequence[int] | np.ndarray,
    decision_at_ns: int | Sequence[int] | np.ndarray,
    candidate_factors: Mapping[str, Sequence[float] | np.ndarray],
    clean_residual_bp_by_horizon: Mapping[str, Sequence[float] | np.ndarray],
    arrival_half_spread_bp: Sequence[float] | np.ndarray,
    prior_liquidity_rmb: Sequence[float] | np.ndarray,
    base_factors: np.ndarray | None = None,
    f5_lock_flags: Sequence[bool] | np.ndarray | None = None,
    oof_dates: Sequence[str] | None = None,
    active_row_masks: Mapping[str, Sequence[bool] | np.ndarray] | None = None,
) -> dict[str, Any]:
    """按 `(date, slot)` 截面外循环累积候选因子的每日正交增量与锁死判别充分统计量。

    采用「截面外循环、因子内循环」：每个 `(date, slot)` 截面仅构造一次基座 SVD 正交基 `Q`
    与各期限目标秩向量，全部候选因子共享后立即释放，彻底消除千万行场景下跨截面缓存的几十 GiB 内存膨胀；
    输出可跨互不相交的日期/板块分片精确无损相加后交由 `finalize_orthogonal_factor_batch` 汇总。
    """
    if not candidate_factors:
        raise ValueError("candidate_factors 不能为空")
    if not clean_residual_bp_by_horizon:
        raise ValueError("clean_residual_bp_by_horizon 至少需提供一个预测期限")

    d_arr = np.asarray(dates)
    n = len(d_arr)
    if n == 0:
        raise ValueError("样本行数不能为空")
    uniq_d_raw = np.unique(d_arr)
    for d_val in uniq_d_raw.tolist():
        ds = dev(str(d_val))
        if ds < OOF:
            raise ValueError("因子正式折外筛选序列不得混入 < 2024-07-01 的预热期样本")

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

    s_arr = np.asarray(slot_keys)
    half_sp = np.asarray(arrival_half_spread_bp)
    liq = np.asarray(prior_liquidity_rmb)
    if s_arr.shape != (n,) or half_sp.shape != (n,) or liq.shape != (n,):
        raise ValueError("slot_keys / arrival_half_spread_bp / prior_liquidity_rmb 长度不一致")

    # 保留原始 dtype（如 float32），仅在单截面小切片内转 float64，避免千万行整表冗余拷贝
    h_keys = [str(h) for h in clean_residual_bp_by_horizon.keys()]
    y_by_h: dict[str, np.ndarray] = {}
    for h, vals in clean_residual_bp_by_horizon.items():
        y = np.asarray(vals)
        if y.shape != (n,) or not np.isfinite(y).all():
            raise ValueError(f"期限 {h!r} 的纯净残差标签长度不符或含 NaN/Inf")
        y_by_h[str(h)] = y

    base_mat: np.ndarray | None = None
    if base_factors is not None:
        b_raw = np.asarray(base_factors)
        base_mat = b_raw[:, None] if b_raw.ndim == 1 else b_raw
        if base_mat.shape[0] != n:
            raise ValueError("base_factors 行数与样本行数不一致")

    lock_arr = None if f5_lock_flags is None else np.asarray(f5_lock_flags, dtype=bool)
    if lock_arr is not None and lock_arr.shape != (n,):
        raise ValueError("f5_lock_flags 长度与样本行数不一致")

    checked_oof = (
        tuple(sorted(str(d) for d in uniq_d_raw.tolist()))
        if oof_dates is None
        else tuple(dev(str(d)) for d in oof_dates)
    )
    if len(checked_oof) < 2 or list(checked_oof) != sorted(set(checked_oof)):
        raise ValueError("oof_dates 必须为至少 2 个严格递增且无重复的 OOF 交易日")
    day_to_idx = {d: i for i, d in enumerate(checked_oof)}
    n_days = len(checked_oof)

    uniq_d_str = np.asarray([str(d) for d in uniq_d_raw.tolist()], dtype=object)
    d_raw_inv = np.searchsorted(uniq_d_raw, d_arr)
    uniq_d_to_oof = np.array([day_to_idx.get(str(d), -1) for d in uniq_d_str.tolist()], dtype=np.int32)
    d_code = uniq_d_to_oof[d_raw_inv]

    uniq_slots, s_inv = np.unique(s_arr, return_inverse=True)
    n_slots = max(1, len(uniq_slots))
    valid_row = d_code >= 0
    sec_key = np.where(valid_row, d_code.astype(np.int64) * n_slots + s_inv.astype(np.int64), -1)
    order = np.argsort(sec_key, kind="stable")
    sk_sorted = sec_key[order]
    first_valid = int(np.searchsorted(sk_sorted, 0, side="left"))
    sections: list[tuple[int, np.ndarray, np.ndarray]] = []
    if first_valid < n:
        sk_v = sk_sorted[first_valid:]
        ord_v = order[first_valid:]
        ch = np.flatnonzero(sk_v[1:] != sk_v[:-1]) + 1 if len(sk_v) > 1 else np.empty(0, dtype=np.intp)
        starts = np.r_[0, ch]
        stops = np.r_[ch, len(sk_v)]
        for st, sp in zip(starts.tolist(), stops.tolist()):
            idx = ord_v[st:sp]
            d_idx = int(sk_v[st] // n_slots)
            if len(idx) >= 10:
                liq_sec = liq[idx].astype(np.float64, copy=False)
                pct = (rankdata(np.where(np.isfinite(liq_sec), liq_sec, 0.0), method="average") - 0.5) / len(idx)
                w_local = (pct >= 0.10) & (pct < 0.90)
            else:
                w_local = np.ones(len(idx), dtype=bool)
            sections.append((d_idx, idx, w_local))

    cand_names = [str(k) for k in candidate_factors.keys()]
    n_cands = len(cand_names)
    n_h = len(h_keys)
    cand_arrays: list[np.ndarray] = []
    act_masks_list: list[np.ndarray | None] = []
    act_counts = np.zeros(n_cands, dtype=np.int64)
    fin_counts = np.zeros(n_cands, dtype=np.int64)

    for ci, f_name in enumerate(cand_names):
        f_arr = np.asarray(candidate_factors[f_name])
        if f_arr.shape != (n,):
            raise ValueError(f"候选因子 {f_name!r} 长度 {f_arr.shape} != {(n,)}")
        cand_arrays.append(f_arr)
        fin = np.isfinite(f_arr)
        if active_row_masks is not None and f_name in active_row_masks:
            act_m = np.asarray(active_row_masks[f_name], dtype=bool)
            if act_m.shape != (n,):
                raise ValueError(f"候选因子 {f_name!r} active_row_masks 长度不符")
            act_masks_list.append(act_m)
            act_counts[ci] = int(np.sum(act_m))
            fin_counts[ci] = int(np.sum(fin & act_m))
        else:
            act_masks_list.append(None)
            act_counts[ci] = n
            fin_counts[ci] = int(np.sum(fin))

    day_raw_ic = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_orth_ic = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_waist_orth_ic = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_buy_top10_bp = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_sell_top10_bp = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_top_half_sp = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_sec_cnt = np.zeros((n_cands, n_h, n_days), dtype=np.int64)
    auc_sum = np.zeros(n_cands, dtype=np.float64)
    auc_cnt = np.zeros(n_cands, dtype=np.int64)
    lift_sum = np.zeros(n_cands, dtype=np.float64)
    lift_cnt = np.zeros(n_cands, dtype=np.int64)

    # 截面外循环：单截面基座 SVD 正交基 Q 与各期限目标秩仅计算一次并立刻释放
    for d_idx, idx, w_local in sections:
        m_sec = len(idx)
        if m_sec < 10:
            continue
        q_sec_cache: dict[bytes, np.ndarray | None] = {}
        y_rank_sec_cache: dict[bytes, list[tuple[np.ndarray | None, np.ndarray | None]]] = {}
        y_sec_f64 = [y_by_h[h][idx].astype(np.float64, copy=False) for h in h_keys]
        hs_sec = half_sp[idx].astype(np.float64, copy=False)
        l_sec = None if lock_arr is None else lock_arr[idx]
        base_sec = None if base_mat is None else base_mat[idx]

        for ci in range(n_cands):
            f_sec = cand_arrays[ci][idx].astype(np.float64, copy=False)
            valid = np.isfinite(f_sec)
            act_m = act_masks_list[ci]
            if act_m is not None:
                valid = valid & act_m[idx]
            n_val = int(valid.sum())
            if n_val < 10:
                continue
            all_v = n_val == m_sec
            f_sub = f_sec if all_v else f_sec[valid]

            if l_sec is not None:
                l_sub = l_sec if all_v else l_sec[valid]
                base_rate = float(np.mean(l_sub))
                if 0.0 < base_rate < 1.0:
                    auc_v = _binary_auc_1d(f_sub, l_sub)
                    if math.isfinite(auc_v):
                        auc_sum[ci] += auc_v
                        auc_cnt[ci] += 1
                    k_t = max(1, n_val // 10)
                    top_idx = np.argsort(f_sub)[-k_t:]
                    lift_sum[ci] += float(np.mean(l_sub[top_idx])) / base_rate
                    lift_cnt[ci] += 1

            if float(np.std(f_sub)) <= 1e-12:
                continue

            sig = b"ALL" if all_v else blake2b(np.packbits(valid).tobytes(), digest_size=8).digest()
            if base_sec is not None:
                if sig in q_sec_cache:
                    q_basis = q_sec_cache[sig]
                else:
                    q_basis = _build_orthogonal_basis(base_sec if all_v else base_sec[valid], n_val)
                    if len(q_sec_cache) < 8:
                        q_sec_cache[sig] = q_basis
                f_orth = _orthogonalize_section(f_sub, None, basis_q=q_basis)
            else:
                f_orth = f_sub - float(np.mean(f_sub))

            rf_sub = rankdata(f_sub, method="average")
            rf_orth = rankdata(f_orth, method="average")
            sf_sub = float(np.std(rf_sub))
            sf_orth = float(np.std(rf_orth))
            rf_sub_z = (rf_sub - float(np.mean(rf_sub))) / sf_sub if sf_sub > 1e-12 else None
            rf_orth_z = (rf_orth - float(np.mean(rf_orth))) / sf_orth if sf_orth > 1e-12 else None

            w_valid = w_local if all_v else w_local[valid]
            n_wv = int(w_valid.sum())
            if n_wv >= 8:
                rf_w = rankdata(f_orth[w_valid], method="average")
                sf_w = float(np.std(rf_w))
                rf_w_z = (rf_w - float(np.mean(rf_w))) / sf_w if sf_w > 1e-12 else None
            else:
                rf_w_z = None

            k_tail = max(1, n_val // 10)
            ord_orth = np.argsort(f_orth)
            top_hi = ord_orth[-k_tail:]
            top_lo = ord_orth[:k_tail]
            hs_sub = hs_sec if all_v else hs_sec[valid]
            sp_tail = float(0.5 * (np.mean(hs_sub[top_hi]) + np.mean(hs_sub[top_lo])))

            y_ranks_for_sig = y_rank_sec_cache.get(sig)
            if y_ranks_for_sig is None:
                y_ranks_for_sig = []
                for hi in range(n_h):
                    y_sub_c = y_sec_f64[hi] if all_v else y_sec_f64[hi][valid]
                    ry_c = rankdata(y_sub_c, method="average")
                    sy_c = float(np.std(ry_c))
                    ry_z_c = (ry_c - float(np.mean(ry_c))) / sy_c if sy_c > 1e-12 else None
                    if n_wv >= 8:
                        ry_wc = rankdata(y_sub_c[w_valid], method="average")
                        sy_wc = float(np.std(ry_wc))
                        ry_wz_c = (ry_wc - float(np.mean(ry_wc))) / sy_wc if sy_wc > 1e-12 else None
                    else:
                        ry_wz_c = None
                    y_ranks_for_sig.append((ry_z_c, ry_wz_c))
                if len(y_rank_sec_cache) < 8:
                    y_rank_sec_cache[sig] = y_ranks_for_sig

            for hi in range(n_h):
                y_sub = y_sec_f64[hi] if all_v else y_sec_f64[hi][valid]
                ry_z, ry_wz = y_ranks_for_sig[hi]
                if ry_z is None:
                    ric = 0.0
                    oic = 0.0
                else:
                    ric = float(np.dot(rf_sub_z, ry_z) / n_val) if rf_sub_z is not None else 0.0
                    oic = float(np.dot(rf_orth_z, ry_z) / n_val) if rf_orth_z is not None else 0.0
                if not (math.isfinite(ric) and math.isfinite(oic)):
                    continue
                if n_wv >= 8:
                    wic = float(np.dot(rf_w_z, ry_wz) / n_wv) if (ry_wz is not None and rf_w_z is not None) else 0.0
                else:
                    wic = oic

                day_raw_ic[ci, hi, d_idx] += ric
                day_orth_ic[ci, hi, d_idx] += oic
                day_waist_orth_ic[ci, hi, d_idx] += wic if math.isfinite(wic) else 0.0
                day_buy_top10_bp[ci, hi, d_idx] += float(np.mean(y_sub[top_hi]))
                day_sell_top10_bp[ci, hi, d_idx] += float(-np.mean(y_sub[top_lo]))
                day_top_half_sp[ci, hi, d_idx] += sp_tail
                day_sec_cnt[ci, hi, d_idx] += 1

    return {
        "oof_dates": checked_oof,
        "h_keys": tuple(h_keys),
        "cand_names": tuple(cand_names),
        "act_counts": act_counts,
        "fin_counts": fin_counts,
        "day_raw_ic": day_raw_ic,
        "day_orth_ic": day_orth_ic,
        "day_waist_orth_ic": day_waist_orth_ic,
        "day_buy_top10_bp": day_buy_top10_bp,
        "day_sell_top10_bp": day_sell_top10_bp,
        "day_top_half_sp": day_top_half_sp,
        "day_sec_cnt": day_sec_cnt,
        "auc_sum": auc_sum,
        "auc_cnt": auc_cnt,
        "lift_sum": lift_sum,
        "lift_cnt": lift_cnt,
    }


def finalize_orthogonal_factor_batch(
    accumulators: Sequence[Mapping[str, Any]],
    *,
    min_coverage_rate: float = 0.05,
) -> dict[str, Any]:
    """合并一个或多个互不相交 `(date, slot)` 分片的截面累积量，产出标准正交因子筛选报告。"""
    if not accumulators:
        raise ValueError("accumulators 不能为空")
    first = accumulators[0]
    checked_oof = tuple(first["oof_dates"])
    h_keys = tuple(first["h_keys"])
    cand_names = tuple(first["cand_names"])
    n_days = len(checked_oof)
    n_cands = len(cand_names)
    n_h = len(h_keys)

    act_counts = np.zeros(n_cands, dtype=np.int64)
    fin_counts = np.zeros(n_cands, dtype=np.int64)
    day_raw_ic = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_orth_ic = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_waist_orth_ic = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_buy_top10_bp = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_sell_top10_bp = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_top_half_sp = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_sec_cnt = np.zeros((n_cands, n_h, n_days), dtype=np.int64)
    auc_sum = np.zeros(n_cands, dtype=np.float64)
    auc_cnt = np.zeros(n_cands, dtype=np.int64)
    lift_sum = np.zeros(n_cands, dtype=np.float64)
    lift_cnt = np.zeros(n_cands, dtype=np.int64)

    for acc in accumulators:
        if tuple(acc["oof_dates"]) != checked_oof or tuple(acc["h_keys"]) != h_keys or tuple(acc["cand_names"]) != cand_names:
            raise ValueError("分片累积量的 oof_dates / h_keys / cand_names 元数据不一致")
        act_counts += acc["act_counts"]
        fin_counts += acc["fin_counts"]
        day_raw_ic += acc["day_raw_ic"]
        day_orth_ic += acc["day_orth_ic"]
        day_waist_orth_ic += acc["day_waist_orth_ic"]
        day_buy_top10_bp += acc["day_buy_top10_bp"]
        day_sell_top10_bp += acc["day_sell_top10_bp"]
        day_top_half_sp += acc["day_top_half_sp"]
        day_sec_cnt += acc["day_sec_cnt"]
        auc_sum += acc["auc_sum"]
        auc_cnt += acc["auc_cnt"]
        lift_sum += acc["lift_sum"]
        lift_cnt += acc["lift_cnt"]

    raw_evals: list[OrthogonalFactorEval] = []
    peak_p_values: list[float] = []
    zeros_days = np.zeros(n_days, dtype=np.float64)

    for ci, f_name in enumerate(cand_names):
        if int(act_counts[ci]) <= 0:
            raise ValueError(f"候选因子 {f_name!r} active_row_masks 全为 False，无激活样本")
        cov = float(fin_counts[ci]) / float(act_counts[ci])
        if cov < min_coverage_rate:
            raise ValueError(
                f"候选因子 {f_name!r} 有效覆盖率 {cov:.3f} < 最低门禁 {min_coverage_rate:.3f}（禁止静默零填充）"
            )

        by_h_out: dict[str, dict[str, Any]] = {}
        orth_t_map: dict[str, float] = {}
        best_p = 1.0

        for hi, h in enumerate(h_keys):
            cnt_h = day_sec_cnt[ci, hi]
            act = cnt_h > 0
            raw_series = np.divide(day_raw_ic[ci, hi], cnt_h, out=np.zeros(n_days), where=act)
            orth_series = np.divide(day_orth_ic[ci, hi], cnt_h, out=np.zeros(n_days), where=act)
            waist_series = np.divide(day_waist_orth_ic[ci, hi], cnt_h, out=np.zeros(n_days), where=act)
            buy_series = np.divide(day_buy_top10_bp[ci, hi], cnt_h, out=np.zeros(n_days), where=act)
            sell_series = np.divide(day_sell_top10_bp[ci, hi], cnt_h, out=np.zeros(n_days), where=act)
            sp_mean = float(np.mean(day_top_half_sp[ci, hi][act] / cnt_h[act])) if act.any() else 0.0

            orth_hac = paired_daily_hac(checked_oof, zeros_days, orth_series)
            waist_hac = paired_daily_hac(checked_oof, zeros_days, waist_series)
            raw_hac = paired_daily_hac(checked_oof, zeros_days, raw_series)

            sign = 1.0 if orth_hac["mean_delta_bp"] >= 0.0 else -1.0
            dir_buy_mean = float(np.mean(buy_series[act])) if sign >= 0 else float(-np.mean(sell_series[act]))
            dir_sell_mean = float(np.mean(sell_series[act])) if sign >= 0 else float(-np.mean(buy_series[act]))

            t_val = 0.0 if orth_hac["t_stat"] is None else float(orth_hac["t_stat"])
            p_val = 1.0 if orth_hac["p_value_two_sided"] is None else float(orth_hac["p_value_two_sided"])
            orth_t_map[h] = t_val
            best_p = min(best_p, p_val)

            by_h_out[h] = {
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

        auc_mean = float(auc_sum[ci] / auc_cnt[ci]) if int(auc_cnt[ci]) > 0 else None
        lift_mean = float(lift_sum[ci] / lift_cnt[ci]) if int(lift_cnt[ci]) > 0 else None

        speed_cls, peak_h, rec_anchor = classify_signal_half_life(orth_t_map)
        raw_evals.append(
            OrthogonalFactorEval(
                factor_name=f_name,
                coverage_rate=cov,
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


def evaluate_orthogonal_factor_batch(
    *,
    dates: Sequence[str] | np.ndarray,
    slot_keys: Sequence[str] | np.ndarray,
    feature_available_at_ns: int | Sequence[int] | np.ndarray,
    decision_at_ns: int | Sequence[int] | np.ndarray,
    candidate_factors: Mapping[str, Sequence[float] | np.ndarray],
    clean_residual_bp_by_horizon: Mapping[str, Sequence[float] | np.ndarray],
    arrival_half_spread_bp: Sequence[float] | np.ndarray,
    prior_liquidity_rmb: Sequence[float] | np.ndarray,
    base_factors: np.ndarray | None = None,
    f5_lock_flags: Sequence[bool] | np.ndarray | None = None,
    oof_dates: Sequence[str] | None = None,
    min_coverage_rate: float = 0.05,
    active_row_masks: Mapping[str, Sequence[bool] | np.ndarray] | None = None,
) -> dict[str, Any]:
    """批量并行评估候选新因子对既有基座的正交增量、多期限衰减谱、腰部 80% 覆盖与锁死排雷能力。

    支持通过 `active_row_masks` 为时段特异因子（如 `>= 09:35` 先验或 `14:35..14:50` 尾盘因子）
    指定合法激活行掩码，在其激活域内独立核验覆盖率与正交增益，避免非激活时段缺失触发误杀或零填充污染。
    """
    acc = accumulate_orthogonal_factor_sections(
        dates=dates,
        slot_keys=slot_keys,
        feature_available_at_ns=feature_available_at_ns,
        decision_at_ns=decision_at_ns,
        candidate_factors=candidate_factors,
        clean_residual_bp_by_horizon=clean_residual_bp_by_horizon,
        arrival_half_spread_bp=arrival_half_spread_bp,
        prior_liquidity_rmb=prior_liquidity_rmb,
        base_factors=base_factors,
        f5_lock_flags=f5_lock_flags,
        oof_dates=oof_dates,
        active_row_masks=active_row_masks,
    )
    return finalize_orthogonal_factor_batch([acc], min_coverage_rate=min_coverage_rate)


class FactorScreenLedger:
    """独立于下游策略 TrialLedger 的并行新因子海选台账（全局累计测试因子数并执行跨批次 BH-FDR 控制）。"""

    def __init__(self, ledger_path: str | Path, *, market: str = "XSHE") -> None:
        if market not in ("XSHE", "XSHG"):
            raise ValueError(f"未知市场: {market!r}")
        self.path = Path(ledger_path)
        self.market = market
        self.batches: list[dict[str, Any]] = []
        self.all_factor_records: list[dict[str, Any]] = []
        if self.path.exists():
            self._load()
        else:
            self.save()

    def _load(self) -> None:
        doc = json.loads(self.path.read_text(encoding="utf-8"))
        assert_zero_security_codes(doc)
        if doc.get("market") != self.market:
            raise ValueError("factor_screen_ledger.json 市场身份不匹配")
        self.batches = list(doc.get("batches", []))
        self.all_factor_records = list(doc.get("all_factor_records", []))

    @property
    def total_factors_screened(self) -> int:
        return len(self.all_factor_records)

    def record_batch(self, batch_id: str, batch_report: Mapping[str, Any]) -> dict[str, Any]:
        b_id = str(batch_id).strip()
        if not b_id:
            raise ValueError("batch_id 不能为空")
        if any(b["batch_id"] == b_id for b in self.batches):
            raise ValueError(f"因子批次 {b_id!r} 已登记，禁止重复覆盖")
        factors_map = batch_report.get("factors", {})
        if not isinstance(factors_map, Mapping) or not factors_map:
            raise ValueError("batch_report.factors 不能为空")

        for fname, fdoc in factors_map.items():
            peak_h = fdoc["peak_horizon"]
            h_doc = fdoc["by_horizon"][peak_h]
            self.all_factor_records.append({
                "batch_id": b_id,
                "factor_name": str(fname),
                "peak_horizon": peak_h,
                "natural_speed_class": fdoc["natural_speed_class"],
                "recommended_anchor": fdoc["recommended_anchor"],
                "orth_rank_ic_mean": h_doc["orth_rank_ic_mean"],
                "orth_rank_ic_t": h_doc["orth_rank_ic_t"],
                "peak_p_value": float(h_doc["orth_rank_ic_p"]),
                "waist_80pct_orth_ic_t": h_doc["waist_80pct_orth_ic_t"],
                "lock_hazard_auc_mean": fdoc.get("lock_hazard_auc_mean"),
            })

        global_q = benjamini_hochberg_fdr([r["peak_p_value"] for r in self.all_factor_records])
        for rec, qv in zip(self.all_factor_records, global_q):
            rec["global_fdr_q_value"] = float(qv)

        global_admitted = [
            r["factor_name"]
            for r in self.all_factor_records
            if r["global_fdr_q_value"] <= 0.05 and abs(float(r["orth_rank_ic_t"] or 0.0)) >= 2.0
        ]
        batch_entry = {
            "batch_id": b_id,
            "recorded_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "batch_size": len(factors_map),
            "cumulative_factors_screened": self.total_factors_screened,
            "global_fdr_admitted_count": len(global_admitted),
        }
        self.batches.append(batch_entry)
        return self.save()

    def save(self) -> dict[str, Any]:
        global_admitted = [
            r["factor_name"]
            for r in self.all_factor_records
            if r.get("global_fdr_q_value", 1.0) <= 0.05 and abs(float(r.get("orth_rank_ic_t") or 0.0)) >= 2.0
        ]
        doc = {
            "schema": "t0fp.factor_screen_ledger.v1",
            "kernel_sha256": eval_kernel_sha256(),
            "market": self.market,
            "total_batches": len(self.batches),
            "total_factors_screened": self.total_factors_screened,
            "global_fdr_admitted_factors": global_admitted,
            "batches": self.batches,
            "all_factor_records": self.all_factor_records,
        }
        assert_zero_security_codes(doc)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_bytes((json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))
        tmp.replace(self.path)
        return doc


DEFAULT_RIDGE_LAMBDA_GRID: tuple[float, ...] = (1e1, 1e2, 1e3, 1e4, 1e5)


def centered_uniform_ranks_by_sections(
    values_2d: np.ndarray,
    section_indices: Sequence[slice | np.ndarray],
    *,
    out_dtype: Any = np.float32,
) -> np.ndarray:
    """在每个 `(date, bucket)` 截面内将有限有效值映射为中心化均匀秩 `u ∈ (-0.5, 0.5)`，缺失项排秩后置 `0.0`。

    严禁对原始缺失值先零填充再排秩，确保缺失行在截面均值附近保持中性而不扭曲尾部分位。
    """
    x = np.asarray(values_2d)
    if x.ndim == 1:
        x = x[:, None]
    n_rows, n_cols = x.shape
    out = np.zeros((n_rows, n_cols), dtype=out_dtype)
    for sec in section_indices:
        block = x[sec]
        m = len(block)
        if m == 0:
            continue
        sec_out = np.zeros((m, n_cols), dtype=out_dtype)
        for j in range(n_cols):
            col = block[:, j]
            fin = np.isfinite(col)
            cnt = int(fin.sum())
            if cnt >= 2:
                vals = col[fin]
                if float(np.max(vals) - np.min(vals)) > 1e-12:
                    r = (rankdata(vals, method="average") - 0.5) / float(cnt) - 0.5
                    sec_out[fin, j] = r.astype(out_dtype, copy=False)
        out[sec] = sec_out
    return out


def fit_ridge_orthogonal_projector_from_gram(
    s_bb: np.ndarray,
    s_bf: np.ndarray,
    n_obs: int,
    *,
    ridge_scale: float = 1e-3,
) -> np.ndarray:
    """按带岭正则最小二乘解正交投影矩阵 `Gamma = (B^T B + ridge_scale * N * I)^{-1} (B^T F)`。"""
    p_b = s_bb.shape[0]
    if p_b == 0 or n_obs <= 0:
        return np.zeros((p_b, s_bf.shape[1]), dtype=np.float64)
    reg = float(ridge_scale) * float(n_obs)
    lhs = np.asarray(s_bb, dtype=np.float64) + reg * np.eye(p_b, dtype=np.float64)
    rhs = np.asarray(s_bf, dtype=np.float64)
    try:
        return np.linalg.solve(lhs, rhs)
    except np.linalg.LinAlgError:
        coef, *_ = np.linalg.lstsq(lhs, rhs, rcond=1e-10)
        return coef


def fit_ridge_orthogonal_projector(
    base_ranks: np.ndarray,
    cand_ranks: np.ndarray,
    *,
    ridge_scale: float = 1e-3,
) -> np.ndarray:
    """在折内已成熟样本集上冻结正交投影矩阵 `Gamma^(k)`。"""
    b = np.asarray(base_ranks, dtype=np.float64)
    f = np.asarray(cand_ranks, dtype=np.float64)
    if b.ndim == 1:
        b = b[:, None]
    if f.ndim == 1:
        f = f[:, None]
    if b.shape[0] != f.shape[0]:
        raise ValueError("base_ranks 与 cand_ranks 行数不一致")
    return fit_ridge_orthogonal_projector_from_gram(b.T @ b, b.T @ f, b.shape[0], ridge_scale=ridge_scale)


def _daily_hac_stats_ex_ante(daily_series: np.ndarray, lag: int = HAC_DEFAULT_LAG) -> tuple[float, float, float]:
    """对严格 `< first_day_k` 的历史日度序列计算 Newey-West HAC(lag=5) 均值、双侧 t 值与 p 值（允许包含预热期日期）。"""
    arr = np.asarray(daily_series, dtype=np.float64)
    arr = arr[np.isfinite(arr)]
    n = len(arr)
    if n < 2:
        return 0.0, 0.0, 1.0
    if not np.any(arr):
        return 0.0, 0.0, 1.0
    eff_lag = min(int(lag), n - 1)
    raw = paired_hac(np.zeros(n, dtype=np.float64), arr, lags=(eff_lag,))
    mean_v = float(raw["mean"])
    row = raw["lags"][str(eff_lag)]
    t_raw = row["t"]
    p_raw = row["p_normal"]
    t_val = 0.0 if (t_raw is None or not math.isfinite(float(t_raw))) else float(t_raw)
    p_val = 1.0 if (p_raw is None or not math.isfinite(float(p_raw))) else float(p_raw)
    return mean_v, t_val, p_val


def admit_orthogonal_factors_ex_ante(
    *,
    first_day: str,
    dates: Sequence[str] | np.ndarray,
    maturity_dates: Sequence[str] | np.ndarray,
    base_ranks: np.ndarray,
    cand_ranks: np.ndarray,
    cand_names: Sequence[str],
    y_target: np.ndarray,
    active_masks_2d: np.ndarray | None = None,
    ridge_scale: float = 1e-3,
    fdr_q_threshold: float = 0.10,
    min_abs_t: float = 1.96,
    hac_lag: int = HAC_DEFAULT_LAG,
) -> dict[str, Any]:
    """严格折内事前正交因子准入算子（仅允许 `< first_day` 且 `maturity_date < first_day` 已成熟样本）：

    1) 运行时硬断言全部输入行严格早于 `first_day` 且已成熟，杜绝全期 `FactorScreenLedger` 反向前视；
    2) 计算并冻结带岭正交投影矩阵 `Gamma^(k)` 及正交秩特征 `F_orth = F - B @ Gamma^(k)`；
    3) 仅在 `date < first_day` 的历史唯一交易日上计算逐日正交 Spearman RankIC、Newey-West HAC(lag=5)
       双侧 `t/p` 值与折内 BH-FDR `q` 值，按 `q <= 0.10 and |t| >= 1.96` 冻结准入集 `A_alpha^(k)`。
    """
    fd = dev(str(first_day))
    d_arr = np.asarray(dates, dtype=str)
    m_arr = np.asarray(maturity_dates, dtype=str)
    n = len(d_arr)
    if n == 0:
        raise ValueError("折内事前准入输入不能为空")
    if np.any(d_arr >= fd):
        raise CausalLeakageError(
            f"折内事前因子准入检测到 date >= first_day ({fd}) 的未来样本泄漏"
        )
    if np.any((m_arr == "open") | (m_arr >= fd)):
        raise CausalLeakageError(
            f"折内事前因子准入检测到跨折未成熟 F5 样本 (maturity >= {fd} 或 'open')"
        )

    b = np.asarray(base_ranks, dtype=np.float64)
    f = np.asarray(cand_ranks, dtype=np.float64)
    y = np.asarray(y_target, dtype=np.float64)
    if b.ndim == 1:
        b = b[:, None]
    if f.ndim == 1:
        f = f[:, None]
    n_cands = f.shape[1]
    if b.shape[0] != n or f.shape[0] != n or y.shape != (n,) or len(cand_names) != n_cands:
        raise ValueError("折内事前因子准入输入维度不一致")

    gamma = fit_ridge_orthogonal_projector(b, f, ridge_scale=ridge_scale)
    f_orth = f - b @ gamma

    # 按单调/分组交易日计算历史逐日正交 Spearman RankIC
    uniq_days, d_inv = np.unique(d_arr, return_inverse=True)
    n_days = len(uniq_days)
    order = np.argsort(d_inv, kind="stable")
    d_sorted = d_inv[order]
    ch = np.flatnonzero(d_sorted[1:] != d_sorted[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
    starts = np.r_[0, ch]
    stops = np.r_[ch, n]
    day_slices = [order[st:sp] for st, sp in zip(starts.tolist(), stops.tolist())]

    daily_ic = np.full((n_days, n_cands), np.nan, dtype=np.float64)
    act_2d = None if active_masks_2d is None else np.asarray(active_masks_2d, dtype=bool)

    for di, idx in enumerate(day_slices):
        if len(idx) < 10:
            continue
        y_d = y[idx]
        y_fin = np.isfinite(y_d)
        if int(y_fin.sum()) < 10:
            continue
        f_d = f_orth[idx]
        if act_2d is None:
            ry = rankdata(y_d[y_fin], method="average")
            sy = float(np.std(ry))
            if sy <= 1e-12:
                continue
            ry_z = (ry - float(np.mean(ry))) / sy
            m_y = len(ry_z)
            for c_i in range(n_cands):
                fc = f_d[y_fin, c_i]
                if float(np.std(fc)) <= 1e-12:
                    daily_ic[di, c_i] = 0.0
                    continue
                rf = rankdata(fc, method="average")
                sf = float(np.std(rf))
                daily_ic[di, c_i] = float(np.dot((rf - float(np.mean(rf))) / sf, ry_z) / m_y) if sf > 1e-12 else 0.0
        else:
            a_d = act_2d[idx]
            for c_i in range(n_cands):
                ok = y_fin & a_d[:, c_i]
                m_ok = int(ok.sum())
                if m_ok < 10:
                    continue
                fc = f_d[ok, c_i]
                yc = y_d[ok]
                if float(np.std(fc)) <= 1e-12 or float(np.std(yc)) <= 1e-12:
                    daily_ic[di, c_i] = 0.0
                    continue
                rf = rankdata(fc, method="average")
                ry = rankdata(yc, method="average")
                sf, sy = float(np.std(rf)), float(np.std(ry))
                if sf > 1e-12 and sy > 1e-12:
                    daily_ic[di, c_i] = float(np.corrcoef(rf, ry)[0, 1])
                else:
                    daily_ic[di, c_i] = 0.0

    means = np.zeros(n_cands, dtype=np.float64)
    t_stats = np.zeros(n_cands, dtype=np.float64)
    p_vals = np.ones(n_cands, dtype=np.float64)
    obs_days = np.zeros(n_cands, dtype=np.int32)
    for c_i in range(n_cands):
        col_ic = daily_ic[:, c_i]
        fin = np.isfinite(col_ic)
        obs_days[c_i] = int(fin.sum())
        if obs_days[c_i] >= 5:
            m_v, t_v, p_v = _daily_hac_stats_ex_ante(col_ic[fin], lag=hac_lag)
            means[c_i], t_stats[c_i], p_vals[c_i] = m_v, t_v, p_v

    q_vals = benjamini_hochberg_fdr(p_vals)
    admitted_mask = (q_vals <= float(fdr_q_threshold)) & (np.abs(t_stats) >= float(min_abs_t))
    admitted_indices = np.flatnonzero(admitted_mask).astype(np.int32).tolist()
    admitted_names = [str(cand_names[i]) for i in admitted_indices]

    audit_factors = {
        str(cand_names[i]): {
            "admitted": bool(admitted_mask[i]),
            "n_days": int(obs_days[i]),
            "orth_rank_ic_mean": float(means[i]),
            "orth_rank_ic_t": float(t_stats[i]),
            "p_value": float(p_vals[i]),
            "fdr_q_value": float(q_vals[i]),
        }
        for i in range(n_cands)
    }

    return {
        "first_day": fd,
        "n_matured_rows": int(n),
        "n_history_days": int(n_days),
        "gamma": gamma,
        "admitted_indices": admitted_indices,
        "admitted_names": admitted_names,
        "factors": audit_factors,
    }


def fit_nested_cv_ridge_on_admitted(
    u_train: np.ndarray,
    z_y_train: np.ndarray,
    month_codes: np.ndarray,
    *,
    lambda_grid: Sequence[float] = DEFAULT_RIDGE_LAMBDA_GRID,
) -> tuple[np.ndarray, float, dict[str, float]]:
    """在折内已成熟样本集的准入正交秩矩阵 `U` 上，按历史月份内部扩展子折选 `lambda*` 并拟合线性 Ridge `beta^(k)`。

    使用按月分块充分统计量 `(U_m^T U_m, U_m^T z_y_m)` 精确求解正规方程，保证 0-ULP 等价且毫秒级收敛。
    """
    u = np.asarray(u_train, dtype=np.float64)
    y = np.asarray(z_y_train, dtype=np.float64)
    mc = np.asarray(month_codes, dtype=np.int32)
    if u.ndim == 1:
        u = u[:, None]
    n_rows, p = u.shape
    if p == 0 or n_rows == 0:
        return np.zeros(p, dtype=np.float64), float(lambda_grid[0]), {}

    uniq_m = np.unique(mc)
    n_m = len(uniq_m)
    m_gram = np.zeros((n_m, p, p), dtype=np.float64)
    m_rhs = np.zeros((n_m, p), dtype=np.float64)
    m_rows: list[np.ndarray] = []
    for mi, mv in enumerate(uniq_m.tolist()):
        idx = np.flatnonzero(mc == mv)
        m_rows.append(idx)
        um = u[idx]
        ym = y[idx]
        m_gram[mi] = um.T @ um
        m_rhs[mi] = um.T @ ym

    eye_p = np.eye(p, dtype=np.float64)
    cv_scores: dict[str, float] = {}
    if n_m < 2:
        best_lam = float(lambda_grid[min(2, len(lambda_grid) - 1)])
        cv_scores[f"{best_lam:g}"] = 0.0
    else:
        best_lam = float(lambda_grid[0])
        best_ic = -math.inf
        cum_g = np.cumsum(m_gram, axis=0)
        cum_r = np.cumsum(m_rhs, axis=0)
        for lam in lambda_grid:
            lam_f = float(lam)
            ics: list[float] = []
            for mi in range(1, n_m):
                g_tr = cum_g[mi - 1]
                r_tr = cum_r[mi - 1]
                try:
                    beta_sub = np.linalg.solve(g_tr + lam_f * eye_p, r_tr)
                except np.linalg.LinAlgError:
                    beta_sub, *_ = np.linalg.lstsq(g_tr + lam_f * eye_p, r_tr, rcond=1e-10)
                idx_va = m_rows[mi]
                if len(idx_va) < 10:
                    continue
                pred_va = u[idx_va] @ beta_sub
                ic_v = _spearman_corr_1d(pred_va, y[idx_va])
                if math.isfinite(ic_v):
                    ics.append(ic_v)
            mean_ic = float(np.mean(ics)) if ics else -1.0
            cv_scores[f"{lam_f:g}"] = mean_ic
            if mean_ic > best_ic:
                best_ic = mean_ic
                best_lam = lam_f

    total_g = np.sum(m_gram, axis=0)
    total_r = np.sum(m_rhs, axis=0)
    try:
        beta = np.linalg.solve(total_g + best_lam * eye_p, total_r)
    except np.linalg.LinAlgError:
        beta, *_ = np.linalg.lstsq(total_g + best_lam * eye_p, total_r, rcond=1e-10)
    return beta, best_lam, cv_scores
