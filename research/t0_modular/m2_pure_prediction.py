"""M2：纯预测与前向分段可加标定引擎（零执行成本、零资金账簿耦合）。

根治要点：
1. 四段无重叠中价特质超额收益增量 (0->5m, 5->15m, 15->45m, 45m->close)，个股事前波动率标准化还原；
2. 有限样本 Student-t 置信惩罚随样本天数减少而严格变严，配合截面分位覆盖率配额门控；
3. 有符号负期望 LCB = mu - z * SE（严禁对负均值取 abs 或截零）；
4. 真实右删失 Kaplan-Meier 生存估计（未开板样本保留在风险集并标记 event_observed=False，严防跨折 T+k 前视）；
5. 组加权岭回归（同共线簇内每列 L2 惩罚乘簇大小 |c|，杜绝克隆特征稀释正则化）+ 真正启用的事后经验贝叶斯收缩校准；
6. 早盘锚点、盘中滚动与卖先力竭模型槽严格隔离。
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Sequence

import numpy as np

from .contracts import (
    RuntimeInvocationLedger,
    SEGMENT_NAMES,
    student_t_finite_sample_z,
)


@dataclass(frozen=True)
class GroupWeightedRidgeModel:
    """带共线簇有效自由度加权与稳健标准化的岭回归模型。"""

    col_means: np.ndarray
    col_stds: np.ndarray
    coef: np.ndarray
    intercept: float
    cluster_sizes: np.ndarray
    alpha_base: float
    n_features: int
    n_clusters: int

    def predict(
        self,
        x: np.ndarray,
        *,
        row_idx: np.ndarray | None = None,
        chunk_rows: int = 2_048,
    ) -> np.ndarray:
        """分块 float32 预测并将缺失值按有限列均值插补（z=0），支持 row_idx 零拷贝读取。"""
        idx_arr = None if row_idx is None else np.asarray(row_idx, dtype=np.int64)
        n = x.shape[0] if idx_arr is None else len(idx_arr)
        if n == 0:
            return np.empty(0, dtype=np.float64)
        m32 = self.col_means.astype(np.float32, copy=False)
        s32 = self.col_stds.astype(np.float32, copy=False)
        c32 = self.coef.astype(np.float32, copy=False)
        out = np.empty(n, dtype=np.float64)
        step = max(1, int(chunk_rows))
        for i0 in range(0, n, step):
            i1 = min(n, i0 + step)
            src = x[idx_arr[i0:i1]] if idx_arr is not None else x[i0:i1]
            blk = np.array(src, dtype=np.float32, copy=True)
            np.copyto(blk, m32[None, :], where=~np.isfinite(blk))
            np.subtract(blk, m32, out=blk)
            np.divide(blk, s32, out=blk)
            np.clip(blk, -6.0, 6.0, out=blk)
            out[i0:i1] = (blk @ c32).astype(np.float64) + self.intercept
        return out


@dataclass(frozen=True)
class PostSelectionShrinkageModel:
    """折外经验贝叶斯事后选择收缩校准器（分桶 Newey-West HAC SE 抑制尾部胜者诅咒）。"""

    slope: float
    intercept: float
    residual_se_daily: float
    bucket_edges: np.ndarray
    bucket_se_daily: np.ndarray
    n_cal_days: int
    z_eff: float
    active: bool

    def predict_mean_se_and_lcb(
        self,
        raw_pred_bp: np.ndarray,
        *,
        runtime_ledger: RuntimeInvocationLedger | None = None,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        arr = np.asarray(raw_pred_bp, dtype=np.float64)
        mu = self.intercept + self.slope * arr
        if len(self.bucket_edges) > 0 and len(self.bucket_se_daily) > 0:
            b_idx = np.clip(np.searchsorted(self.bucket_edges, arr, side="right"), 0, len(self.bucket_se_daily) - 1)
            se_vec = self.bucket_se_daily[b_idx]
        else:
            se_vec = np.full_like(mu, self.residual_se_daily, dtype=np.float64)
        # 严格有符号下置信界：mu < 0 时 LCB 更负，绝不取 abs(mu) 或截零！
        lcb = mu - self.z_eff * se_vec
        if runtime_ledger is not None:
            for v in np.ravel(lcb)[: min(64, lcb.size)]:
                runtime_ledger.record("post_selection_shrinkage", float(v))
            runtime_ledger.record("bellman_segment_lcb", float(np.nanmedian(lcb)) if lcb.size else 0.0)
        return mu, se_vec, lcb

    def predict_mean_and_lcb(
        self,
        raw_pred_bp: np.ndarray,
        *,
        runtime_ledger: RuntimeInvocationLedger | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        mu, _se_vec, lcb = self.predict_mean_se_and_lcb(raw_pred_bp, runtime_ledger=runtime_ledger)
        return mu, lcb


@dataclass(frozen=True)
class RightCensoredKMPrior:
    """真实右删失 Kaplan-Meier 涨跌停额外尾损估计器。"""

    prior_by_board_bp: dict[str, float]
    global_prior_bp: float
    n_observed_by_board: dict[str, int]
    n_censored_by_board: dict[str, int]

    def lookup_bp(
        self,
        board_label: str,
        *,
        runtime_ledger: RuntimeInvocationLedger | None = None,
    ) -> float:
        val = float(self.prior_by_board_bp.get(board_label, self.global_prior_bp))
        if runtime_ledger is not None:
            runtime_ledger.record("km_right_censored_hazard", val)
        return val


@dataclass(frozen=True)
class PredictionPacket:
    """M2 输出给 M3 的纯中价分段预期与风险率包（零点差/冲击/资金耦合）。"""

    model_slot: str  # opening_anchor | intraday_rolling | sell_exhaustion
    segment_mean_bp: np.ndarray  # [N, 4]
    segment_lcb_bp: np.ndarray  # [N, 4]
    hazard_prob: np.ndarray  # [N] 涨跌停锁死概率
    expected_tail_loss_bp: np.ndarray  # [N] 右删失 KM 条件额外尾损
    total_gross_lcb_bp: np.ndarray  # [N] 最优累积期权下界（未扣执行成本与税费）
    cs_rank_pct: np.ndarray  # [N] 当日截面分位 (0..1, 1 为最优)
    z_eff_by_seg: dict[str, float]
    post_selection_audits: dict[str, dict[str, Any]]
    km_prior: RightCensoredKMPrior
    segment_se_bp: np.ndarray = None  # type: ignore[assignment]  # [N, 4]
    cum_lcb_by_horizon_bp: np.ndarray = None  # type: ignore[assignment]  # [N, 4]
    optimal_horizon_idx: np.ndarray = None  # type: ignore[assignment]  # [N] in {0,1,2,3}


def compute_newey_west_se(daily_series: np.ndarray, *, max_lag: int = 5) -> float:
    """计算日序列 Newey-West HAC 均值标准误。"""
    y = np.asarray(daily_series, dtype=np.float64)
    y = y[np.isfinite(y)]
    t = len(y)
    if t < 2:
        return float("inf")
    yc = y - float(np.mean(y))
    gamma0 = float(np.dot(yc, yc) / float(t))
    var_lr = gamma0
    lag_lim = min(int(max_lag), t - 1)
    for lag in range(1, lag_lim + 1):
        w = 1.0 - float(lag) / float(lag_lim + 1)
        cov = float(np.dot(yc[lag:], yc[:-lag]) / float(t))
        var_lr += 2.0 * w * cov
    var_lr = max(gamma0 * 0.25, var_lr)
    return math.sqrt(var_lr / float(t))


def signed_lcb(mu: float | np.ndarray, se: float | np.ndarray, z_eff: float) -> float | np.ndarray:
    """严格有符号下置信界：mu - z_eff * se（禁止截零或对负均值取 abs）。"""
    return mu - float(z_eff) * se


def kaplan_meier_mean_with_right_censoring(
    durations: np.ndarray,
    event_observed: np.ndarray,
    *,
    tail_floor_bp: float = 0.0,
) -> float:
    """真实右删失 Kaplan-Meier 生存函数曲线下面积（均值估计，Efron 尾闭合）。"""
    d = np.asarray(durations, dtype=np.float64)
    ev = np.asarray(event_observed, dtype=bool)
    ok = np.isfinite(d) & (d >= 0.0)
    d = d[ok]
    ev = ev[ok]
    if len(d) == 0:
        return float(tail_floor_bp)
    order = np.argsort(d, kind="mergesort")
    d = d[order]
    ev = ev[order]
    uniq_t = np.unique(d)
    surv = 1.0
    prev_t = 0.0
    area = 0.0
    n_at_risk = float(len(d))
    for t_val in uniq_t:
        area += surv * (float(t_val) - prev_t)
        at_t = d == t_val
        n_ev = float(np.sum(ev[at_t]))
        n_all = float(np.sum(at_t))
        if n_at_risk > 0.0 and n_ev > 0.0:
            surv *= max(0.0, 1.0 - n_ev / n_at_risk)
        n_at_risk -= n_all
        prev_t = float(t_val)
    # 末尾若仍有未开板的右删失样本，按 surv * max_duration 保守下界补充（绝不丢弃删失观测）
    if surv > 1e-9 and len(uniq_t) > 0:
        area += surv * max(float(tail_floor_bp), 0.25 * float(uniq_t[-1]))
    return max(float(tail_floor_bp), float(area))


def fit_right_censored_km_prior(
    *,
    day_idx: np.ndarray,
    settle_day_idx: np.ndarray,
    is_locked: np.ndarray,
    cutoff_limit_ret_bp: np.ndarray,
    realized_ret_bp: np.ndarray,
    board_labels: Sequence[str],
    fold_start_day_idx: int,
    purge_days: int = 1,
    min_obs: int = 10,
    default_10pct_bp: float = 180.0,
    default_20pct_bp: float = 360.0,
) -> RightCensoredKMPrior:
    """拟合防跨折前视泄漏的真实右删失 KM 涨跌停额外尾损先验。

    关键约束：
    - 只纳入 day_idx < fold_start_day_idx - purge_days 的历史锁死事件；
    - 对于截止日尚未开板（settle_day_idx >= strict_lim）的连续锁死样本，
      严禁丢弃或读取未来 realized_ret_bp，保留在风险集中并标记 event_observed = False。
    """
    strict_lim = int(fold_start_day_idx) - max(1, int(purge_days))
    d_arr = np.asarray(day_idx, dtype=np.int64)
    s_arr = np.asarray(settle_day_idx, dtype=np.int64)
    lck = np.asarray(is_locked, dtype=bool)
    cut = np.asarray(cutoff_limit_ret_bp, dtype=np.float64)
    real = np.asarray(realized_ret_bp, dtype=np.float64)
    boards = np.asarray(board_labels, dtype=object)

    eligible = (d_arr < strict_lim) & lck & np.isfinite(cut)
    observed_mask = eligible & (s_arr < strict_lim) & np.isfinite(real)
    censored_mask = eligible & (~observed_mask)

    # 持续观测的额外尾损下界：已开板取实际 extra_loss；未开板取已累积等待天数×单板保守增量作为删失时点
    dur_all = np.zeros(len(d_arr), dtype=np.float64)
    ev_all = np.zeros(len(d_arr), dtype=bool)
    dur_all[observed_mask] = np.maximum(0.0, cut[observed_mask] - real[observed_mask])
    ev_all[observed_mask] = True
    wait_days = np.maximum(1.0, (float(strict_lim) - d_arr[censored_mask].astype(np.float64)))
    is_20_cens = np.array([b in ("创业板", "科创板") for b in boards[censored_mask]], dtype=bool)
    dur_all[censored_mask] = wait_days * np.where(is_20_cens, 0.5 * default_20pct_bp, 0.5 * default_10pct_bp)
    ev_all[censored_mask] = False

    elig_idx = np.flatnonzero(eligible)
    if len(elig_idx) >= min_obs:
        global_prior = kaplan_meier_mean_with_right_censoring(dur_all[elig_idx], ev_all[elig_idx])
    else:
        global_prior = float(default_10pct_bp)

    prior_map: dict[str, float] = {}
    obs_cnt_map: dict[str, int] = {}
    cens_cnt_map: dict[str, int] = {}
    for b_lbl in ("沪主板", "深主板", "创业板", "科创板"):
        m_b = eligible & (boards == b_lbl)
        n_obs = int(np.sum(m_b & ev_all))
        n_cen = int(np.sum(m_b & (~ev_all)))
        obs_cnt_map[b_lbl] = n_obs
        cens_cnt_map[b_lbl] = n_cen
        default_b = default_20pct_bp if b_lbl in ("创业板", "科创板") else default_10pct_bp
        if int(np.sum(m_b)) >= min_obs:
            prior_map[b_lbl] = max(
                float(default_b) * 0.25,
                kaplan_meier_mean_with_right_censoring(dur_all[m_b], ev_all[m_b]),
            )
        else:
            prior_map[b_lbl] = max(global_prior, float(default_b))

    return RightCensoredKMPrior(
        prior_by_board_bp=prior_map,
        global_prior_bp=float(global_prior),
        n_observed_by_board=obs_cnt_map,
        n_censored_by_board=cens_cnt_map,
    )


def compute_collinear_cluster_sizes(x_std: np.ndarray, *, corr_threshold: float = 0.90) -> np.ndarray:
    """识别共线特征簇并返回每列所属簇大小 |c|（保留全部有效列，靠惩罚加权杜绝正则稀释）。"""
    f = x_std.shape[1]
    if f <= 1:
        return np.ones(f, dtype=np.float64)
    # 采样至多 8192 行估算相关性，避免无关 O(N F^2) 开销
    n = x_std.shape[0]
    if n > 8192:
        pick = np.linspace(0, n - 1, 8192, dtype=np.int64)
        sub = x_std[pick]
    else:
        sub = x_std
    cov = (sub.T @ sub) / max(1.0, float(sub.shape[0]))
    diag = np.sqrt(np.maximum(1e-12, np.diag(cov)))
    corr = np.abs(cov / np.outer(diag, diag))
    # 并查集聚合强相关克隆特征簇
    parent = list(range(f))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for i in range(f):
        for j in range(i + 1, f):
            if corr[i, j] >= corr_threshold:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[rj] = ri
    counts: dict[int, int] = {}
    roots = [find(i) for i in range(f)]
    for r in roots:
        counts[r] = counts.get(r, 0) + 1
    return np.asarray([float(counts[r]) for r in roots], dtype=np.float64)


def _compute_nan_aware_stats_chunked(
    x: np.ndarray,
    ok_idx: np.ndarray,
    *,
    chunk_rows: int = 2_048,
) -> tuple[np.ndarray, np.ndarray]:
    """分块仅用有限观测统计列均值与标准差，避免缺失值补零拉偏标准化参数。"""
    f = x.shape[1]
    cnt = np.zeros(f, dtype=np.int64)
    s1 = np.zeros(f, dtype=np.float64)
    s2 = np.zeros(f, dtype=np.float64)
    n_ok = len(ok_idx)
    step = max(1, int(chunk_rows))
    for i0 in range(0, n_ok, step):
        sel = ok_idx[i0 : min(n_ok, i0 + step)]
        blk = np.asarray(x[sel], dtype=np.float64)
        fin = np.isfinite(blk)
        b_clean = np.where(fin, blk, 0.0)
        cnt += np.sum(fin, axis=0)
        s1 += np.sum(b_clean, axis=0)
        s2 += np.sum(b_clean * b_clean, axis=0)
    means = np.where(cnt > 0, s1 / np.maximum(1, cnt), 0.0)
    var = np.where(cnt > 1, np.maximum(0.0, s2 / np.maximum(1, cnt) - means * means), 1.0)
    stds = np.sqrt(var)
    stds = np.where((cnt <= 1) | (stds < 1e-8), 1.0, stds)
    return means, stds


def _impute_and_standardize_chunk(
    blk_raw: np.ndarray,
    means: np.ndarray,
    stds: np.ndarray,
) -> np.ndarray:
    blk = np.array(blk_raw, dtype=np.float64, copy=True)
    np.copyto(blk, means[None, :], where=~np.isfinite(blk))
    np.subtract(blk, means, out=blk)
    np.divide(blk, stds, out=blk)
    np.clip(blk, -6.0, 6.0, out=blk)
    return blk


def fit_group_weighted_ridge(
    x_train: np.ndarray,
    y_train: np.ndarray,
    *,
    row_idx: np.ndarray | None = None,
    alpha_base: float = 10.0,
    corr_threshold: float = 0.90,
    chunk_rows: int = 2_048,
) -> GroupWeightedRidgeModel:
    """分块全量拟合组加权岭回归：仅按有限值标准化，同簇 k 个克隆各加 k * alpha_base 惩罚。"""
    y = np.asarray(y_train, dtype=np.float64)
    ok_local = np.flatnonzero(np.isfinite(y))
    n = len(ok_local)
    f = x_train.shape[1]
    if n < 5 or f == 0:
        y_mu = float(np.mean(y[ok_local])) if n > 0 else 0.0
        return GroupWeightedRidgeModel(
            col_means=np.zeros(f, dtype=np.float64),
            col_stds=np.ones(f, dtype=np.float64),
            coef=np.zeros(f, dtype=np.float64),
            intercept=y_mu,
            cluster_sizes=np.ones(f, dtype=np.float64),
            alpha_base=float(alpha_base),
            n_features=f,
            n_clusters=max(1, f),
        )
    ok_global = ok_local if row_idx is None else np.asarray(row_idx, dtype=np.int64)[ok_local]
    y_ok = y[ok_local]
    y_mu = float(np.mean(y_ok))
    yc_all = y_ok - y_mu
    means, stds = _compute_nan_aware_stats_chunked(x_train, ok_global, chunk_rows=chunk_rows)

    sample_pos = np.linspace(0, n - 1, min(n, 8192), dtype=np.int64)
    z_sample = _impute_and_standardize_chunk(x_train[ok_global[sample_pos]], means, stds)
    cluster_sizes = compute_collinear_cluster_sizes(z_sample, corr_threshold=corr_threshold)
    del z_sample

    gram = np.zeros((f, f), dtype=np.float64)
    rhs = np.zeros(f, dtype=np.float64)
    step = max(1, int(chunk_rows))
    for i0 in range(0, n, step):
        i1 = min(n, i0 + step)
        z_blk = _impute_and_standardize_chunk(x_train[ok_global[i0:i1]], means, stds)
        gram += z_blk.T @ z_blk
        rhs += z_blk.T @ yc_all[i0:i1]
    gram[np.diag_indices(f)] += float(alpha_base) * cluster_sizes
    coef = np.linalg.solve(gram, rhs)
    n_clusters = int(round(float(np.sum(1.0 / np.maximum(1.0, cluster_sizes)))))
    return GroupWeightedRidgeModel(
        col_means=means,
        col_stds=stds,
        coef=coef,
        intercept=y_mu,
        cluster_sizes=cluster_sizes,
        alpha_base=float(alpha_base),
        n_features=f,
        n_clusters=max(1, n_clusters),
    )


def fit_group_weighted_ridge_multi(
    x_train: np.ndarray,
    y_train_2d: np.ndarray,
    *,
    row_idx: np.ndarray | None = None,
    alpha_base: float = 10.0,
    corr_threshold: float = 0.90,
    chunk_rows: int = 2_048,
) -> list[GroupWeightedRidgeModel]:
    """一次流式扫描共享 Gram 矩阵同时拟合全部 K 个目标列（内存 O(F^2)，速度提升 K 倍）。"""
    ym = np.asarray(y_train_2d, dtype=np.float64)
    k_cols = ym.shape[1]
    ok_local = np.flatnonzero(np.all(np.isfinite(ym), axis=1))
    n = len(ok_local)
    f = x_train.shape[1]
    if n < 5 or f == 0:
        return [
            fit_group_weighted_ridge(
                x_train,
                ym[:, k],
                row_idx=row_idx,
                alpha_base=alpha_base,
                corr_threshold=corr_threshold,
                chunk_rows=chunk_rows,
            )
            for k in range(k_cols)
        ]
    ok_global = ok_local if row_idx is None else np.asarray(row_idx, dtype=np.int64)[ok_local]
    y_ok = ym[ok_local]
    y_mus = np.mean(y_ok, axis=0)
    yc_all = y_ok - y_mus[None, :]
    means, stds = _compute_nan_aware_stats_chunked(x_train, ok_global, chunk_rows=chunk_rows)

    sample_pos = np.linspace(0, n - 1, min(n, 8192), dtype=np.int64)
    z_sample = _impute_and_standardize_chunk(x_train[ok_global[sample_pos]], means, stds)
    cluster_sizes = compute_collinear_cluster_sizes(z_sample, corr_threshold=corr_threshold)
    del z_sample

    gram = np.zeros((f, f), dtype=np.float64)
    rhs = np.zeros((f, k_cols), dtype=np.float64)
    step = max(1, int(chunk_rows))
    for i0 in range(0, n, step):
        i1 = min(n, i0 + step)
        z_blk = _impute_and_standardize_chunk(x_train[ok_global[i0:i1]], means, stds)
        gram += z_blk.T @ z_blk
        rhs += z_blk.T @ yc_all[i0:i1]
    gram[np.diag_indices(f)] += float(alpha_base) * cluster_sizes
    coefs = np.linalg.solve(gram, rhs)
    n_clusters = max(1, int(round(float(np.sum(1.0 / np.maximum(1.0, cluster_sizes))))))
    return [
        GroupWeightedRidgeModel(
            col_means=means,
            col_stds=stds,
            coef=coefs[:, k].copy(),
            intercept=float(y_mus[k]),
            cluster_sizes=cluster_sizes,
            alpha_base=float(alpha_base),
            n_features=f,
            n_clusters=n_clusters,
        )
        for k in range(k_cols)
    ]


def demean_by_day_and_slot(
    values: np.ndarray,
    day_idx: np.ndarray,
    slot_idx: np.ndarray | None = None,
) -> np.ndarray:
    """按 (day_idx, session_slot) 做截面去均值，彻底剥离大盘 Beta 漂移。"""
    y = np.asarray(values, dtype=np.float64).copy()
    d = np.asarray(day_idx, dtype=np.int64)
    if slot_idx is None:
        keys = d
    else:
        keys = d * 64 + np.asarray(slot_idx, dtype=np.int64)
    for kv in np.unique(keys):
        m = (keys == kv) & np.isfinite(y)
        if np.any(m):
            y[m] -= float(np.mean(y[m]))
    return y


def fit_post_selection_shrinkage(
    val_pred_bp: np.ndarray,
    val_true_bp: np.ndarray,
    val_day_idx: np.ndarray,
    *,
    alpha_family: float = 0.05,
    n_comparisons: int = 4,
    min_cal_days: int = 5,
    n_buckets: int = 5,
    min_slope: float = 0.0,
    max_slope: float = 1.25,
) -> PostSelectionShrinkageModel:
    """在未见验证折上做经验贝叶斯斜率收缩，并按预测分位数分桶计算日级 Newey-West HAC SE。"""
    p = np.asarray(val_pred_bp, dtype=np.float64)
    y = np.asarray(val_true_bp, dtype=np.float64)
    d = np.asarray(val_day_idx, dtype=np.int64)
    ok = np.isfinite(p) & np.isfinite(y)
    p, y, d = p[ok], y[ok], d[ok]
    uniq_days = np.unique(d)
    n_days = len(uniq_days)
    z_eff = student_t_finite_sample_z(n_days, alpha_family=alpha_family, n_comparisons=n_comparisons)
    if n_days < min_cal_days or len(p) < 20:
        se_fb = float(np.std(y)) / math.sqrt(max(1, n_days)) if len(y) > 1 else 50.0
        se_fb = max(1.0, se_fb)
        return PostSelectionShrinkageModel(
            slope=0.0,
            intercept=0.0,
            residual_se_daily=se_fb,
            bucket_edges=np.array([], dtype=np.float64),
            bucket_se_daily=np.array([se_fb], dtype=np.float64),
            n_cal_days=n_days,
            z_eff=z_eff,
            active=False,
        )
    p_mu = float(np.mean(p))
    y_mu = float(np.mean(y))
    p_var = float(np.dot(p - p_mu, p - p_mu))
    raw_slope = float(np.dot(p - p_mu, y - y_mu) / p_var) if p_var > 1e-8 else 0.0
    slope = float(np.clip(raw_slope, min_slope, max_slope))
    intercept = float(y_mu - slope * p_mu)
    resid = y - (intercept + slope * p)
    daily_resid = np.array([float(np.mean(resid[d == dv])) for dv in uniq_days], dtype=np.float64)
    se_hac_all = compute_newey_west_se(daily_resid, max_lag=min(5, max(1, n_days // 5)))
    if not math.isfinite(se_hac_all):
        se_hac_all = max(1.0, float(np.std(daily_resid)) / math.sqrt(max(1, n_days)))
    # 融合日级 HAC 均差 SE 与个股异质残差波动下界，严防去均值后日均残差塌缩为 0.5bp 假精确！
    obs_std_all = float(np.std(resid)) if len(resid) > 1 else 20.0
    se_daily = max(1.5, se_hac_all, 0.08 * obs_std_all / math.sqrt(max(1, n_days)))

    # 分桶计算日级残差 HAC + 异质离散度 SE，抑制尾部胜者诅咒与异方差低估
    nb = max(1, min(int(n_buckets), len(p) // max(10, n_days)))
    if nb >= 2:
        qs = np.linspace(0.0, 1.0, nb + 1)[1:-1]
        edges = np.quantile(p, qs)
        edges = np.unique(edges)
        n_eff_b = len(edges) + 1
        b_assign = np.searchsorted(edges, p, side="right")
        b_se = np.full(n_eff_b, se_daily, dtype=np.float64)
        for bi in range(n_eff_b):
            mb = b_assign == bi
            b_days = np.unique(d[mb])
            if len(b_days) >= min_cal_days:
                dr_b = np.array([float(np.mean(resid[mb & (d == dv)])) for dv in b_days], dtype=np.float64)
                se_b_hac = compute_newey_west_se(dr_b, max_lag=min(5, max(1, len(b_days) // 5)))
                obs_std_b = float(np.std(resid[mb])) if int(np.sum(mb)) > 1 else obs_std_all
                se_b_disp = 0.08 * obs_std_b / math.sqrt(max(1, len(b_days)))
                cand = max(se_b_hac if math.isfinite(se_b_hac) else 0.0, se_b_disp)
                b_se[bi] = max(se_daily * 0.5, 1.5, cand)
    else:
        edges = np.array([], dtype=np.float64)
        b_se = np.array([se_daily], dtype=np.float64)

    return PostSelectionShrinkageModel(
        slope=slope,
        intercept=intercept,
        residual_se_daily=se_daily,
        bucket_edges=edges,
        bucket_se_daily=b_se,
        n_cal_days=n_days,
        z_eff=z_eff,
        active=True,
    )


def compute_cross_sectional_rank_pct(
    scores: np.ndarray,
    day_idx: np.ndarray,
    decision_ns: np.ndarray | None = None,
) -> np.ndarray:
    """Causal cross-sectional percentile rank (0..1).

    When ``decision_ns`` is supplied, ranks strictly within each simultaneous
    grid slice (>=30 rows) in ascending chronological order and ranks sparse
    asynchronous wakeup rows (<30 rows) against the most recently observed
    earlier grid slice, preventing same-day future-slot leakage.
    """
    s = np.asarray(scores, dtype=np.float64)
    d = np.asarray(day_idx, dtype=np.int64)
    t_arr = None if decision_ns is None else np.asarray(decision_ns, dtype=np.int64)
    out = np.full(len(s), np.nan, dtype=np.float64)
    for dv in np.unique(d):
        m_day = (d == dv) & np.isfinite(s)
        idx_day = np.flatnonzero(m_day)
        if len(idx_day) == 0:
            continue
        if t_arr is None:
            if len(idx_day) == 1:
                out[idx_day[0]] = 1.0
                continue
            ord_i = np.argsort(s[idx_day], kind="mergesort")
            ranks = np.empty(len(idx_day), dtype=np.float64)
            ranks[ord_i] = np.linspace(0.0, 1.0, len(idx_day))
            out[idx_day] = ranks
            continue

        latest_grid_sorted: np.ndarray | None = None
        for t_val in np.unique(t_arr[idx_day]):
            idx_t = idx_day[t_arr[idx_day] == t_val]
            n_t = len(idx_t)
            if n_t >= 30:
                ord_i = np.argsort(s[idx_t], kind="mergesort")
                ranks = np.empty(n_t, dtype=np.float64)
                ranks[ord_i] = np.linspace(0.0, 1.0, n_t)
                out[idx_t] = ranks
                latest_grid_sorted = s[idx_t][ord_i]
            elif latest_grid_sorted is not None and len(latest_grid_sorted) > 0:
                out[idx_t] = np.searchsorted(latest_grid_sorted, s[idx_t], side="right") / float(
                    len(latest_grid_sorted)
                )
            elif n_t > 1:
                ord_i = np.argsort(s[idx_t], kind="mergesort")
                ranks = np.empty(n_t, dtype=np.float64)
                ranks[ord_i] = np.linspace(0.0, 1.0, n_t)
                out[idx_t] = ranks
            else:
                out[idx_t[0]] = 0.5
    return out


def fit_predict_segments_fold(
    *,
    model_slot: str,
    x_train: np.ndarray,
    y_seg_train_bp: np.ndarray,
    sigma_train_bp: np.ndarray,
    x_val: np.ndarray,
    y_seg_val_bp: np.ndarray,
    sigma_val_bp: np.ndarray,
    day_val: np.ndarray,
    x_test: np.ndarray,
    sigma_test_bp: np.ndarray,
    day_test: np.ndarray,
    km_prior: RightCensoredKMPrior,
    test_board_labels: Sequence[str],
    day_train: np.ndarray | None = None,
    slot_train: np.ndarray | None = None,
    slot_val: np.ndarray | None = None,
    enforce_cross_sectional_demean: bool = True,
    alpha_base: float = 20.0,
    hazard_base_prob: float = 0.002,
    hazard_test_prob: np.ndarray | None = None,
    runtime_ledger: RuntimeInvocationLedger | None = None,
    use_lgbm_residual: bool = False,
    train_idx: np.ndarray | None = None,
    val_idx: np.ndarray | None = None,
    test_idx: np.ndarray | None = None,
    decision_test: np.ndarray | None = None,
) -> PredictionPacket:
    """在单折上独立拟合四段无重叠纯中价特质收益预测与事后收缩校准（支持 row_idx 零拷贝视图）。"""
    tr_idx_arr = None if train_idx is None else np.asarray(train_idx, dtype=np.int64)
    va_idx_arr = None if val_idx is None else np.asarray(val_idx, dtype=np.int64)
    te_idx_arr = None if test_idx is None else np.asarray(test_idx, dtype=np.int64)
    n_train = x_train.shape[0] if tr_idx_arr is None else len(tr_idx_arr)
    n_val = x_val.shape[0] if va_idx_arr is None else len(va_idx_arr)
    n_test = x_test.shape[0] if te_idx_arr is None else len(te_idx_arr)
    seg_mu = np.zeros((n_test, 4), dtype=np.float64)
    seg_se = np.zeros((n_test, 4), dtype=np.float64)
    seg_lcb = np.zeros((n_test, 4), dtype=np.float64)
    z_map: dict[str, float] = {}
    audits: dict[str, dict[str, Any]] = {}

    s_tr = np.maximum(5.0, np.nan_to_num(np.asarray(sigma_train_bp, dtype=np.float64), nan=50.0))
    s_va = np.maximum(5.0, np.nan_to_num(np.asarray(sigma_val_bp, dtype=np.float64), nan=50.0))
    s_te = np.maximum(5.0, np.nan_to_num(np.asarray(sigma_test_bp, dtype=np.float64), nan=50.0))

    # 各段先按 (day, slot) 截面去均值剥离大盘漂移，再按个股事前波动率标准化（共享一次 Gram 矩阵提速 4 倍）
    seg_scales = np.array([math.sqrt(float([1.0, 2.0, 9.0, 24.0][i])) for i in range(4)], dtype=np.float64)
    y_tr_z_mat = np.empty((n_train, 4), dtype=np.float64)
    y_va_bp_mat = np.empty((n_val, 4), dtype=np.float64)
    for seg_i in range(4):
        raw_y_tr = np.asarray(y_seg_train_bp[:, seg_i], dtype=np.float64)
        y_va_bp = np.asarray(y_seg_val_bp[:, seg_i], dtype=np.float64)
        if enforce_cross_sectional_demean:
            if day_train is not None:
                raw_y_tr = demean_by_day_and_slot(raw_y_tr, day_train, slot_train)
            y_va_bp = demean_by_day_and_slot(y_va_bp, day_val, slot_val)
        y_tr_z_mat[:, seg_i] = np.clip(raw_y_tr / (s_tr * seg_scales[seg_i]), -6.0, 6.0)
        y_va_bp_mat[:, seg_i] = y_va_bp

    ridges = fit_group_weighted_ridge_multi(x_train, y_tr_z_mat, row_idx=tr_idx_arr, alpha_base=alpha_base)
    for seg_i, seg_name in enumerate(SEGMENT_NAMES):
        seg_scale = float(seg_scales[seg_i])
        ridge = ridges[seg_i]
        pred_va_bp = ridge.predict(x_val, row_idx=va_idx_arr) * (s_va * seg_scale)
        pred_te_bp = ridge.predict(x_test, row_idx=te_idx_arr) * (s_te * seg_scale)
        y_va_bp = y_va_bp_mat[:, seg_i]
        y_tr_z = y_tr_z_mat[:, seg_i]

        if use_lgbm_residual and n_train >= 500:
            try:
                import lightgbm as lgb

                x_tr_lgb = x_train[tr_idx_arr] if tr_idx_arr is not None else x_train
                x_va_lgb = x_val[va_idx_arr] if va_idx_arr is not None else x_val
                x_te_lgb = x_test[te_idx_arr] if te_idx_arr is not None else x_test
                resid_tr = np.nan_to_num(y_tr_z - ridge.predict(x_train, row_idx=tr_idx_arr), nan=0.0)
                model = lgb.LGBMRegressor(
                    n_estimators=40,
                    learning_rate=0.05,
                    num_leaves=15,
                    min_child_samples=50,
                    subsample=0.8,
                    colsample_bytree=0.8,
                    n_jobs=1,
                    verbose=-1,
                    random_state=42 + seg_i,
                )
                model.fit(np.nan_to_num(x_tr_lgb, nan=0.0), resid_tr)
                pred_va_bp = pred_va_bp + 0.5 * model.predict(np.nan_to_num(x_va_lgb, nan=0.0)) * (s_va * seg_scale)
                pred_te_bp = pred_te_bp + 0.5 * model.predict(np.nan_to_num(x_te_lgb, nan=0.0)) * (s_te * seg_scale)
            except ImportError:
                pass

        cal = fit_post_selection_shrinkage(
            pred_va_bp, y_va_bp, day_val, alpha_family=0.05, n_comparisons=4
        )
        mu_te, se_te, lcb_te = cal.predict_mean_se_and_lcb(pred_te_bp, runtime_ledger=runtime_ledger)
        seg_mu[:, seg_i] = mu_te
        seg_se[:, seg_i] = se_te
        seg_lcb[:, seg_i] = lcb_te
        z_map[seg_name] = float(cal.z_eff)
        audits[seg_name] = {
            "slope": float(cal.slope),
            "intercept": float(cal.intercept),
            "residual_se_daily": float(cal.residual_se_daily),
            "n_cal_days": int(cal.n_cal_days),
            "z_eff": float(cal.z_eff),
            "n_features": int(ridge.n_features),
            "n_clusters": int(ridge.n_clusters),
        }

    # 方差可加累积下置信界：对四段无重叠增量按 RSS 叠加标准误，严禁简单累加单段 SE 或截零
    cum_mu = np.cumsum(seg_mu, axis=1)
    cum_se = np.sqrt(np.cumsum(seg_se ** 2, axis=1))
    z_vec = np.array([z_map[nm] for nm in SEGMENT_NAMES], dtype=np.float64)
    cum_lcb = cum_mu - cum_se * z_vec[None, :]
    opt_h = np.argmax(cum_lcb, axis=1).astype(np.int64) if n_test > 0 else np.empty(0, dtype=np.int64)
    total_lcb = cum_lcb[np.arange(n_test), opt_h] if n_test > 0 else np.empty(0, dtype=np.float64)
    haz = (
        np.clip(np.asarray(hazard_test_prob, dtype=np.float64), 0.0, 1.0)
        if hazard_test_prob is not None
        else np.full(n_test, float(hazard_base_prob), dtype=np.float64)
    )
    e_tail = np.asarray(
        [km_prior.lookup_bp(b_lbl, runtime_ledger=runtime_ledger) for b_lbl in test_board_labels],
        dtype=np.float64,
    )
    rank_pct = compute_cross_sectional_rank_pct(total_lcb, day_test, decision_ns=decision_test)
    return PredictionPacket(
        model_slot=model_slot,
        segment_mean_bp=seg_mu,
        segment_lcb_bp=seg_lcb,
        hazard_prob=haz,
        expected_tail_loss_bp=e_tail,
        total_gross_lcb_bp=total_lcb,
        cs_rank_pct=rank_pct,
        z_eff_by_seg=z_map,
        post_selection_audits=audits,
        km_prior=km_prior,
        segment_se_bp=seg_se,
        cum_lcb_by_horizon_bp=cum_lcb,
        optimal_horizon_idx=opt_h,
    )
