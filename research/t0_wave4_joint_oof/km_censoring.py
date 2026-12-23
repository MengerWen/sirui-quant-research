"""W4-P10：D_core 与 D_val 未成熟 F5 样本的分层 Kaplan-Meier 右截尾模块。

核心不变量：
1. 任何 `f5_settle_day_idx >= boundary_day_idx - purge_days` 的样本（对 D_core 取
   `B = val_first_day`，对 D_val 取 `B = first_day_k`）严禁删除（防尾部幸存者偏差）且
   严禁读取越过边界的重开价（防跨折 F5 校准泄漏）；
2. 仅使用折内严格成熟的历史样本（`f5_settle_day_idx < boundary_day_idx - purge_days`）
   按 `market x {10%, 20%}` 板块分层估计 Kaplan-Meier 额外尾损条件期望；
3. 对未成熟样本按截点涨跌停价截断并扣除对应分层的 KM 额外尾损先验，显式标记 `is_censored=True`；
4. 仅 308 日 OOF 评估与账簿结算保留原始未截尾真实 F5 结算。
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Sequence

import numpy as np

from research.t0_eval_fixture.eval_kernel import CausalLeakageError


def _board_pct_bucket(board_str: str) -> str:
    b = str(board_str).strip().lower()
    if b in ("688", "300", "star", "chinext", "20pct", "20%"):
        return "20pct"
    return "10pct"


def _norm_market(mkt_str: str) -> str:
    m = str(mkt_str).strip().upper()
    if m in ("XSHE", "SZ", "SZSE"):
        return "XSHE"
    if m in ("XSHG", "SH", "SSE"):
        return "XSHG"
    return m


def _kaplan_meier_mean_excess_loss(
    excess_losses_bp: np.ndarray,
    event_observed: np.ndarray,
) -> float:
    """对非负额外尾损（单位 bp）执行离散 Kaplan-Meier 生存积分估计条件期望 E[L]。"""
    losses = np.asarray(excess_losses_bp, dtype=np.float64)
    obs = np.asarray(event_observed, dtype=bool)
    fin = np.isfinite(losses) & (losses >= 0.0)
    losses = losses[fin]
    obs = obs[fin]
    n = len(losses)
    if n == 0:
        return 0.0
    order = np.argsort(losses, kind="mergesort")
    l_s = losses[order]
    o_s = obs[order]

    uniq_t = np.unique(l_s[o_s])
    if len(uniq_t) == 0:
        return float(np.max(l_s))

    # Right-continuous survival S(t) = prod_{u <= t} (1 - d_u / n_u); E[L] = integral_0^{t_max} S(t) dt
    s_val = 1.0
    prev_t = 0.0
    area = 0.0
    for t in uniq_t.tolist():
        area += s_val * (t - prev_t)
        at_risk = int(np.count_nonzero(l_s >= t))
        events = int(np.count_nonzero((l_s == t) & o_s))
        if at_risk > 0:
            s_val *= max(0.0, 1.0 - float(events) / float(at_risk))
        prev_t = t
    # 若最大观测值为右截尾且 S(t_max) > 0，保守保留尾部面积下界 S(t_max) * (max_loss - prev_t)
    max_t = float(l_s[-1])
    if s_val > 0.0 and max_t > prev_t:
        area += s_val * (max_t - prev_t)
    return max(0.0, float(area))


@dataclass(frozen=True)
class StratifiedKMF5Prior:
    """按 market x {10%, 20%} 分层的 Kaplan-Meier F5 额外尾损先验。"""

    boundary_day_idx: int
    purge_days: int
    strict_mature_limit_day_idx: int
    side: str
    prior_by_stratum_bp: dict[str, float]
    counts_by_stratum: dict[str, int]
    global_fallback_bp: float
    default_board_prior_bp: dict[str, float]


def fit_stratified_km_f5_tail_prior(
    *,
    day_idx: np.ndarray,
    f5_settle_day_idx: np.ndarray,
    is_f5_locked: np.ndarray,
    cutoff_limit_ret_bp: np.ndarray,
    realized_f5_ret_bp: np.ndarray,
    markets: Sequence[str] | np.ndarray,
    boards: Sequence[str] | np.ndarray,
    boundary_day_idx: int,
    purge_days: int = 1,
    side: str = "buy",
    min_stratum_obs: int = 5,
    default_10pct_prior_bp: float = 250.0,
    default_20pct_prior_bp: float = 450.0,
) -> StratifiedKMF5Prior:
    """严格仅用 `f5_settle_day_idx < boundary_day_idx - purge_days` 成熟样本拟合 KM 尾损先验。"""
    if side not in ("buy", "sell"):
        raise ValueError(f"非法方向 side={side!r}")
    b_idx = int(boundary_day_idx)
    p_days = int(purge_days)
    if p_days < 0:
        raise ValueError(f"purge_days 不能为负: {p_days}")
    strict_lim = b_idx - p_days

    d_arr = np.asarray(day_idx, dtype=np.int64)
    s_arr = np.asarray(f5_settle_day_idx, dtype=np.int64)
    lck = np.asarray(is_f5_locked, dtype=bool)
    cut_ret = np.asarray(cutoff_limit_ret_bp, dtype=np.float64)
    real_ret = np.asarray(realized_f5_ret_bp, dtype=np.float64)
    m_arr = np.asarray(markets, dtype=object)
    br_arr = np.asarray(boards, dtype=object)

    n = len(d_arr)
    if any(len(a) != n for a in (s_arr, lck, cut_ret, real_ret, m_arr, br_arr)):
        raise ValueError("fit_stratified_km_f5_tail_prior 输入数组长度不一致")

    # 严格排除一切未成熟样本及当日越界行：绝不读取 s_arr >= strict_lim 的 realized_f5_ret_bp
    mature_mask = (d_arr < strict_lim) & (s_arr < strict_lim)
    locked_mature = mature_mask & lck & np.isfinite(cut_ret) & np.isfinite(real_ret)

    default_map = {"10pct": float(default_10pct_prior_bp), "20pct": float(default_20pct_prior_bp)}
    all_excess = np.maximum(0.0, cut_ret[locked_mature] - real_ret[locked_mature])
    if len(all_excess) >= min_stratum_obs:
        global_fb = _kaplan_meier_mean_excess_loss(all_excess, np.ones(len(all_excess), dtype=bool))
    else:
        global_fb = float(default_10pct_prior_bp)

    strata = np.array(
        [f"{_norm_market(m)}.{_board_pct_bucket(b)}" for m, b in zip(m_arr.tolist(), br_arr.tolist())],
        dtype=object,
    )
    prior_map: dict[str, float] = {}
    counts_map: dict[str, int] = {}
    for mkt_t in ("XSHE", "XSHG"):
        for pct_t in ("10pct", "20pct"):
            sk = f"{mkt_t}.{pct_t}"
            idx = np.flatnonzero(locked_mature & (strata == sk))
            counts_map[sk] = int(len(idx))
            if len(idx) >= min_stratum_obs:
                ex_loss = np.maximum(0.0, cut_ret[idx] - real_ret[idx])
                # 将非极端回撤也视作已观测事件，按 KM 积分估计平均额外尾损
                prior_map[sk] = _kaplan_meier_mean_excess_loss(ex_loss, np.ones(len(ex_loss), dtype=bool))
            else:
                # 稀疏层向全局成熟 KM 与保守板块默认先验取较大值（保守护栏）
                prior_map[sk] = max(global_fb, default_map[pct_t]) if len(all_excess) < min_stratum_obs else max(global_fb, 0.5 * default_map[pct_t])

    return StratifiedKMF5Prior(
        boundary_day_idx=b_idx,
        purge_days=p_days,
        strict_mature_limit_day_idx=strict_lim,
        side=side,
        prior_by_stratum_bp=prior_map,
        counts_by_stratum=counts_map,
        global_fallback_bp=float(global_fb),
        default_board_prior_bp=default_map,
    )


def censor_immature_f5_targets(
    *,
    raw_target_bp: np.ndarray,
    cutoff_limit_ret_bp: np.ndarray,
    day_idx: np.ndarray,
    f5_settle_day_idx: np.ndarray,
    is_f5_locked: np.ndarray,
    markets: Sequence[str] | np.ndarray,
    boards: Sequence[str] | np.ndarray,
    prior: StratifiedKMF5Prior,
    split_name: str = "D_core",
    assert_no_post_boundary_sample_day: bool = True,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """对 D_core 或 D_val 内所有 `f5_settle_day_idx >= B - purge_days` 样本实施 KM 右截尾。

    零删行：输出长度严格等于输入长度。
    对被截尾样本，输出值完全由 `cutoff_limit_ret_bp - prior[stratum]` 决定，
    与 `raw_target_bp` 中任何越界重开价彻底解耦（满足投毒不变性）。
    """
    raw_y = np.asarray(raw_target_bp, dtype=np.float64)
    cut_ret = np.asarray(cutoff_limit_ret_bp, dtype=np.float64)
    d_arr = np.asarray(day_idx, dtype=np.int64)
    s_arr = np.asarray(f5_settle_day_idx, dtype=np.int64)
    lck = np.asarray(is_f5_locked, dtype=bool)
    m_arr = np.asarray(markets, dtype=object)
    br_arr = np.asarray(boards, dtype=object)

    n = len(raw_y)
    if any(len(a) != n for a in (cut_ret, d_arr, s_arr, lck, m_arr, br_arr)):
        raise ValueError("censor_immature_f5_targets 输入数组长度不一致")
    if assert_no_post_boundary_sample_day and n > 0 and int(np.max(d_arr)) >= prior.boundary_day_idx:
        raise CausalLeakageError(
            f"W4-P10 {split_name} 含越过折边界的样本日: max_day_idx={int(np.max(d_arr))} >= B={prior.boundary_day_idx}"
        )

    strict_lim = prior.strict_mature_limit_day_idx
    # 凡结算日 >= B - purge_days 且为锁死/未成熟样本，一律截尾而不读取 raw_y（杜绝跨界泄漏）
    immature_mask = s_arr >= strict_lim
    censored_mask = immature_mask & (lck | (s_arr > d_arr) | (s_arr >= prior.boundary_day_idx))

    out_y = raw_y.copy()
    censored_pos = np.flatnonzero(censored_mask)
    if len(censored_pos) > 0:
        for i in censored_pos.tolist():
            sk = f"{_norm_market(str(m_arr[i]))}.{_board_pct_bucket(str(br_arr[i]))}"
            excess_bp = float(prior.prior_by_stratum_bp.get(sk, prior.global_fallback_bp))
            c_val = float(cut_ret[i])
            if not math.isfinite(c_val):
                c_val = 0.0
            out_y[i] = c_val - max(0.0, excess_bp)

    audit = {
        "split_name": str(split_name),
        "boundary_day_idx": int(prior.boundary_day_idx),
        "purge_days": int(prior.purge_days),
        "strict_mature_limit_day_idx": int(strict_lim),
        "side": prior.side,
        "rows_in": int(n),
        "rows_out": int(len(out_y)),
        "rows_dropped": 0,
        "immature_rows_count": int(np.count_nonzero(immature_mask)),
        "censored_rows_count": int(len(censored_pos)),
        "prior_by_stratum_bp": dict(sorted(prior.prior_by_stratum_bp.items())),
        "counts_by_stratum": dict(sorted(prior.counts_by_stratum.items())),
    }
    return out_y, censored_mask, audit
