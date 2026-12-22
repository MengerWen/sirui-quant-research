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
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
from scipy.stats import norm, rankdata

from .dev_catalog import DEV_MAX_DATE, assert_zero_security_codes
from .eval_kernel import (
    CausalLeakageError,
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


def _orthogonalize_section(
    f_vec: np.ndarray,
    base_mat: np.ndarray | None,
) -> np.ndarray:
    """在单截面有效子集上对既有基座矩阵做最小二乘正交残差化。"""
    f_clean = f_vec - float(np.mean(f_vec))
    if base_mat is None or base_mat.size == 0:
        return f_clean
    b = np.atleast_2d(np.asarray(base_mat, dtype=np.float64))
    if b.shape[0] != len(f_vec):
        b = b.T
    valid_cols = []
    for j in range(b.shape[1]):
        col = b[:, j]
        col = np.where(np.isfinite(col), col, np.nanmedian(col) if np.isfinite(col).any() else 0.0)
        std = float(np.std(col))
        if std > 1e-10:
            valid_cols.append((col - float(np.mean(col))) / std)
    if not valid_cols:
        return f_clean
    design = np.column_stack([np.ones(len(f_vec), dtype=np.float64), *valid_cols])
    if len(f_vec) <= design.shape[1] + 2:
        return f_clean
    coef, *_ = np.linalg.lstsq(design, f_clean, rcond=1e-8)
    return f_clean - design @ coef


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
) -> dict[str, Any]:
    """批量并行评估候选新因子对既有基座的正交增量、多期限衰减谱、腰部 80% 覆盖与锁死排雷能力。"""
    if not candidate_factors:
        raise ValueError("candidate_factors 不能为空")
    if not clean_residual_bp_by_horizon:
        raise ValueError("clean_residual_bp_by_horizon 至少需提供一个预测期限")

    d_arr = np.asarray([dev(str(d)) for d in dates], dtype=object)
    n = len(d_arr)
    if n == 0:
        raise ValueError("样本行数不能为空")
    if any(str(d) < OOF for d in d_arr):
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

    s_arr = np.asarray([str(s) for s in slot_keys], dtype=object)
    half_sp = np.asarray(arrival_half_spread_bp, dtype=np.float64)
    liq = np.asarray(prior_liquidity_rmb, dtype=np.float64)
    if s_arr.shape != (n,) or half_sp.shape != (n,) or liq.shape != (n,):
        raise ValueError("slot_keys / arrival_half_spread_bp / prior_liquidity_rmb 长度不一致")

    y_by_h = {str(h): np.asarray(vals, dtype=np.float64) for h, vals in clean_residual_bp_by_horizon.items()}
    for h, y in y_by_h.items():
        if y.shape != (n,) or not np.isfinite(y).all():
            raise ValueError(f"期限 {h!r} 的纯净残差标签长度不符或含 NaN/Inf")

    base_mat: np.ndarray | None = None
    if base_factors is not None:
        b_raw = np.asarray(base_factors, dtype=np.float64)
        base_mat = b_raw[:, None] if b_raw.ndim == 1 else b_raw
        if base_mat.shape[0] != n:
            raise ValueError("base_factors 行数与样本行数不一致")

    lock_arr = None if f5_lock_flags is None else np.asarray(f5_lock_flags, dtype=bool)
    if lock_arr is not None and lock_arr.shape != (n,):
        raise ValueError("f5_lock_flags 长度与样本行数不一致")

    checked_oof = tuple(sorted({str(d) for d in d_arr})) if oof_dates is None else tuple(dev(str(d)) for d in oof_dates)
    if len(checked_oof) < 2 or list(checked_oof) != sorted(set(checked_oof)):
        raise ValueError("oof_dates 必须为至少 2 个严格递增且无重复的 OOF 交易日")
    day_to_idx = {d: i for i, d in enumerate(checked_oof)}
    n_days = len(checked_oof)

    # 预构建 (date, slot) 截面索引及各截面腰部 [10%, 90%) 流动性掩码
    sections: list[tuple[int, np.ndarray, np.ndarray]] = []
    for d in checked_oof:
        d_idx = day_to_idx[d]
        d_mask = d_arr == d
        if not np.any(d_mask):
            continue
        for s in sorted(set(s_arr[d_mask].tolist())):
            idx = np.flatnonzero(d_mask & (s_arr == s))
            if len(idx) >= 10:
                pct = (rankdata(np.where(np.isfinite(liq[idx]), liq[idx], 0.0), method="average") - 0.5) / len(idx)
                w_local = (pct >= 0.10) & (pct < 0.90)
            else:
                w_local = np.ones(len(idx), dtype=bool)
            sections.append((d_idx, idx, w_local))

    raw_evals: list[OrthogonalFactorEval] = []
    peak_p_values: list[float] = []

    for f_name, f_vals in candidate_factors.items():
        f_arr = np.asarray(f_vals, dtype=np.float64)
        if f_arr.shape != (n,):
            raise ValueError(f"候选因子 {f_name!r} 长度 {f_arr.shape} != {(n,)}")
        finite_mask = np.isfinite(f_arr)
        cov = float(np.mean(finite_mask))
        if cov < min_coverage_rate:
            raise ValueError(
                f"候选因子 {f_name!r} 有效覆盖率 {cov:.3f} < 最低门禁 {min_coverage_rate:.3f}（禁止静默零填充）"
            )

        by_h_out: dict[str, dict[str, Any]] = {}
        orth_t_map: dict[str, float] = {}
        best_p = 1.0

        for h, y_vec in y_by_h.items():
            day_raw_ic = np.zeros(n_days, dtype=np.float64)
            day_orth_ic = np.zeros(n_days, dtype=np.float64)
            day_waist_orth_ic = np.zeros(n_days, dtype=np.float64)
            day_buy_top10_bp = np.zeros(n_days, dtype=np.float64)
            day_sell_top10_bp = np.zeros(n_days, dtype=np.float64)
            day_top_half_sp = np.zeros(n_days, dtype=np.float64)
            day_sec_cnt = np.zeros(n_days, dtype=np.int64)

            for d_idx, idx, w_local in sections:
                valid = finite_mask[idx]
                if int(valid.sum()) < 10:
                    continue
                sub_idx = idx[valid]
                f_sub = f_arr[sub_idx]
                if float(np.std(f_sub)) <= 1e-12:
                    continue
                y_sub = y_vec[sub_idx]
                b_sub = None if base_mat is None else base_mat[sub_idx]
                f_orth = _orthogonalize_section(f_sub, b_sub)

                ric = _spearman_corr_1d(f_sub, y_sub)
                oic = _spearman_corr_1d(f_orth, y_sub)
                if not (math.isfinite(ric) and math.isfinite(oic)):
                    continue

                w_valid = w_local[valid]
                wic = _spearman_corr_1d(f_orth[w_valid], y_sub[w_valid]) if int(w_valid.sum()) >= 8 else oic

                # 基于正交残差因子符号校准方向：衡量头部 10% 买侧与头部 10% 卖侧毛中价边际及 BESM
                k_tail = max(1, len(f_orth) // 10)
                ord_orth = np.argsort(f_orth)
                top_hi = ord_orth[-k_tail:]
                top_lo = ord_orth[:k_tail]

                day_raw_ic[d_idx] += ric
                day_orth_ic[d_idx] += oic
                day_waist_orth_ic[d_idx] += wic if math.isfinite(wic) else 0.0
                day_buy_top10_bp[d_idx] += float(np.mean(y_sub[top_hi]))
                day_sell_top10_bp[d_idx] += float(-np.mean(y_sub[top_lo]))
                day_top_half_sp[d_idx] += float(
                    0.5 * (np.mean(half_sp[sub_idx[top_hi]]) + np.mean(half_sp[sub_idx[top_lo]]))
                )
                day_sec_cnt[d_idx] += 1

            act = day_sec_cnt > 0
            raw_series = np.divide(day_raw_ic, day_sec_cnt, out=np.zeros(n_days), where=act)
            orth_series = np.divide(day_orth_ic, day_sec_cnt, out=np.zeros(n_days), where=act)
            waist_series = np.divide(day_waist_orth_ic, day_sec_cnt, out=np.zeros(n_days), where=act)
            buy_series = np.divide(day_buy_top10_bp, day_sec_cnt, out=np.zeros(n_days), where=act)
            sell_series = np.divide(day_sell_top10_bp, day_sec_cnt, out=np.zeros(n_days), where=act)
            sp_mean = float(np.mean(day_top_half_sp[act] / day_sec_cnt[act])) if act.any() else 0.0

            orth_hac = paired_daily_hac(checked_oof, np.zeros(n_days), orth_series)
            waist_hac = paired_daily_hac(checked_oof, np.zeros(n_days), waist_series)
            raw_hac = paired_daily_hac(checked_oof, np.zeros(n_days), raw_series)

            # 自动支持负向因子（反转方向）：按折外正交均值绝对值评估真实预测锐度，同时保留带符号 t 值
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

        # 涨跌停锁死尾部风险排雷区分度 (Hazard AUC & Top-Decile Lift)
        auc_mean: float | None = None
        lift_mean: float | None = None
        if lock_arr is not None:
            aucs: list[float] = []
            lifts: list[float] = []
            for _, idx, _ in sections:
                valid = finite_mask[idx]
                if int(valid.sum()) < 10:
                    continue
                sub_idx = idx[valid]
                l_sub = lock_arr[sub_idx]
                base_rate = float(np.mean(l_sub))
                if 0.0 < base_rate < 1.0:
                    auc_v = _binary_auc_1d(f_arr[sub_idx], l_sub)
                    if math.isfinite(auc_v):
                        aucs.append(auc_v)
                    k_t = max(1, len(sub_idx) // 10)
                    top_idx = np.argsort(f_arr[sub_idx])[-k_t:]
                    lifts.append(float(np.mean(l_sub[top_idx])) / base_rate)
            if aucs:
                auc_mean = float(np.mean(aucs))
                lift_mean = float(np.mean(lifts))

        speed_cls, peak_h, rec_anchor = classify_signal_half_life(orth_t_map)
        raw_evals.append(
            OrthogonalFactorEval(
                factor_name=str(f_name),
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
