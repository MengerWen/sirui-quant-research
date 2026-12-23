"""波次 3 轨 C 市场漂移护卫（P2）：同期限 beta_h、+5s 因果漂移头与双侧对称净 Beta 漂移惩罚。

核心不变量：
1. 宽基基准映射：CSI300 -> IF/300，CSI500 -> IC/500，CSI1000/CSI2000/NON_INDEX_LIQUID -> IM/1000/2000；
2. 同期限因果 beta_h：优先消费轨 A 导出列，否则仅用 [T-20, T-1] 已成熟历史同期限 h 收益滚动估算；
3. +5s 因果漂移头：硬断言 mkt_feat_avail_ns <= decision_at_ns，严锁 < first_day_k - purge_days；
4. 双侧带符号对称作用（非配对单腿）：
   - 买先腿：gross_edge_lcb_bp = resid_edge_lcb_bp + beta_h * mkt_drift_lcb_bp
   - 卖先腿：gross_edge_lcb_bp = resid_edge_lcb_bp - beta_h * mkt_drift_ucb_bp
   中性市场买卖两侧受完全对称不确定性扣减，杜绝只护卖侧导致买侧笔数膨胀；
5. U4 同刻配对：已对冲 Beta 名义敞口零漂移惩罚，仅对未配平残余净 Beta 名义敞口施加带符号漂移。
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Sequence

import numpy as np

from research.t0_eval_fixture.dev_catalog import assert_zero_security_codes
from research.t0_eval_fixture.eval_kernel import CausalLeakageError
from research.t0_wave2.dual_base_synthesis_v1 import LCB_95_Z
try:
    from scripts.verify_guard_efficiency import min_safe_float64_eps
except ImportError:
    def min_safe_float64_eps(max_abs_scale: float, min_ulp_mult: float = 8.0) -> float:
        return math.ulp(abs(float(max_abs_scale))) * float(min_ulp_mult)

BENCHMARK_IF_300 = "IF_CSI300"
BENCHMARK_IC_500 = "IC_CSI500"
BENCHMARK_IM_1000_2000 = "IM_CSI1000_2000"

POOL_TO_BENCHMARK: dict[str, str] = {
    "CSI300": BENCHMARK_IF_300,
    "CSI500": BENCHMARK_IC_500,
    "CSI1000": BENCHMARK_IM_1000_2000,
    "CSI2000": BENCHMARK_IM_1000_2000,
    "NON_INDEX_LIQUID": BENCHMARK_IM_1000_2000,
}

DEFAULT_BETA_MIN = 0.10
DEFAULT_BETA_MAX = 3.50
DEFAULT_BETA_SHRINKAGE_OBS = 5.0


def resolve_matched_benchmark(pool_slice: str) -> str:
    """将成分股原生底仓池映射为匹配的宽基/期指基准标识。"""
    key = str(pool_slice).strip().upper()
    if key in POOL_TO_BENCHMARK:
        return POOL_TO_BENCHMARK[key]
    raise ValueError(
        f"无法直接映射切片 {pool_slice!r} 至期指基准；CSI1800/CUSTOM 须传入成分股原生 pool_slice"
    )


def estimate_rolling_horizon_beta_h(
    *,
    day_idx: np.ndarray,
    maturity_day_idx: np.ndarray,
    code_id: np.ndarray,
    stock_ret_h_bp: np.ndarray,
    bench_ret_h_bp: np.ndarray,
    n_days: int,
    n_codes: int,
    lookback_days: int = 20,
    shrinkage_obs: float = DEFAULT_BETA_SHRINKAGE_OBS,
    prior_beta: np.ndarray | float = 1.0,
    track_a_beta_h: np.ndarray | None = None,
    beta_min: float = DEFAULT_BETA_MIN,
    beta_max: float = DEFAULT_BETA_MAX,
) -> tuple[np.ndarray, np.ndarray]:
    """用 [T-20, T-1] 日内同期限 h 已成熟收益滚动估算因果 beta_h，返回 (beta_h, used_track_a_mask)。

    严格零当日 T 泄漏：评估日 d 仅读取 day_idx in [max(0, d-lookback_days), d-1] 且 maturity_day_idx < d 的样本。
    若提供 track_a_beta_h，有限且处于 [0.05, 10.0] 的行优先直接采用轨 A 导出值。
    """
    n = len(day_idx)
    d_arr = np.asarray(day_idx, dtype=np.int64)
    m_arr = np.asarray(maturity_day_idx, dtype=np.int64)
    c_arr = np.asarray(code_id, dtype=np.int64)
    rs_arr = np.asarray(stock_ret_h_bp, dtype=np.float64)
    rb_arr = np.asarray(bench_ret_h_bp, dtype=np.float64)

    if any(len(a) != n for a in (m_arr, c_arr, rs_arr, rb_arr)):
        raise ValueError("estimate_rolling_horizon_beta_h 输入数组长度不一致")

    if np.isscalar(prior_beta):
        prior_row = np.full(n, float(prior_beta), dtype=np.float64)
    else:
        prior_row = np.asarray(prior_beta, dtype=np.float64)
        prior_row = np.where(np.isfinite(prior_row) & (prior_row > 0.05) & (prior_row < 10.0), prior_row, 1.0)

    out_beta = np.clip(prior_row, beta_min, beta_max)
    used_track_a = np.zeros(n, dtype=bool)
    fin_pair = np.isfinite(rs_arr) & np.isfinite(rb_arr)

    # 按天预分桶以快速执行 [d-20, d-1] 滚动协方差/方差
    day_rows: list[np.ndarray] = [np.empty(0, dtype=np.int64) for _ in range(n_days)]
    order = np.argsort(d_arr, kind="mergesort")
    d_sorted = d_arr[order]
    chg = np.flatnonzero(np.diff(d_sorted) != 0) + 1
    sts = np.concatenate(([0], chg))
    ens = np.concatenate((chg, [n]))
    for st, en in zip(sts.tolist(), ens.tolist()):
        dv = int(d_sorted[st])
        if 0 <= dv < n_days:
            day_rows[dv] = order[st:en]

    for d_cur in range(n_days):
        cur_idx = day_rows[d_cur]
        if len(cur_idx) == 0:
            continue
        lo_d = max(0, d_cur - int(lookback_days))
        if lo_d >= d_cur:
            continue
        hist_parts = [day_rows[dp] for dp in range(lo_d, d_cur) if len(day_rows[dp]) > 0]
        if not hist_parts:
            continue
        h_idx = np.concatenate(hist_parts)
        h_mat = h_idx[(m_arr[h_idx] < d_cur) & fin_pair[h_idx]]
        if len(h_mat) < 2:
            continue

        hc = c_arr[h_mat]
        xs = rs_arr[h_mat]
        xb = rb_arr[h_mat]

        cnt = np.bincount(hc, minlength=n_codes).astype(np.float64)
        sum_b = np.bincount(hc, weights=xb, minlength=n_codes)
        sum_s = np.bincount(hc, weights=xs, minlength=n_codes)
        sum_bb = np.bincount(hc, weights=xb * xb, minlength=n_codes)
        sum_bs = np.bincount(hc, weights=xb * xs, minlength=n_codes)

        cur_c = c_arr[cur_idx]
        nc = cnt[cur_c]
        has_obs = nc >= 2.0
        if np.any(has_obs):
            cc = cur_c[has_obs]
            nk = cnt[cc]
            mean_b = sum_b[cc] / nk
            mean_s = sum_s[cc] / nk
            var_b = np.maximum(0.0, sum_bb[cc] / nk - mean_b * mean_b)
            cov_bs = sum_bs[cc] / nk - mean_b * mean_s
            valid_var = var_b > 1e-8
            raw_b = np.where(valid_var, cov_bs / np.maximum(var_b, 1e-8), prior_row[cur_idx[has_obs]])
            w_obs = np.where(valid_var, nk, 0.0)
            shrunk = (w_obs * raw_b + float(shrinkage_obs) * prior_row[cur_idx[has_obs]]) / (
                w_obs + float(shrinkage_obs)
            )
            out_beta[cur_idx[has_obs]] = np.clip(shrunk, beta_min, beta_max)

    if track_a_beta_h is not None:
        ta = np.asarray(track_a_beta_h, dtype=np.float64)
        if len(ta) != n:
            raise ValueError("track_a_beta_h 长度不一致")
        ok_ta = np.isfinite(ta) & (ta >= 0.05) & (ta <= 10.0)
        out_beta[ok_ta] = np.clip(ta[ok_ta], beta_min, beta_max)
        used_track_a = ok_ta

    return out_beta, used_track_a


# =============================================================================
# 二、因果 +5s 大盘/ETF 绝对漂移头 MarketDriftHead
# =============================================================================

@dataclass(frozen=True)
class MarketDriftPrediction:
    mkt_drift_bp: np.ndarray
    mkt_drift_lcb_bp: np.ndarray
    mkt_drift_ucb_bp: np.ndarray
    mkt_drift_se_bp: np.ndarray


class MarketDriftHead:
    """分基准（IF/IC/IM）拟合大盘/ETF(+5s)短期绝对漂移头及其保守置信区间 [lcb, ucb]。"""

    def __init__(
        self,
        *,
        purge_days: int = 1,
        ridge_alpha: float = 5.0,
        lcb_z: float = LCB_95_Z,
        default_se_bp: float = 5.0,
    ) -> None:
        self.purge_days = int(purge_days)
        self.ridge_alpha = float(ridge_alpha)
        self.lcb_z = float(lcb_z)
        self.default_se_bp = float(default_se_bp)
        self._models: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}

    @staticmethod
    def _assert_plus5s_causal(mkt_feat_avail_ns: np.ndarray, decision_at_ns: np.ndarray, ctx: str) -> None:
        av = np.asarray(mkt_feat_avail_ns, dtype=np.int64)
        dec = np.asarray(decision_at_ns, dtype=np.int64)
        if len(av) != len(dec):
            raise ValueError(f"MarketDriftHead({ctx}) 时间戳长度不一致")
        bad = np.flatnonzero(av > dec)
        if len(bad):
            i = int(bad[0])
            raise CausalLeakageError(
                f"MarketDriftHead({ctx}) 违约：大盘/ETF 特征可用时戳 {int(av[i])} > decision_at_ns {int(dec[i])}"
            )

    def fit(
        self,
        *,
        mkt_X: np.ndarray,
        mkt_ret_h_bp: np.ndarray,
        benchmark_id: Sequence[str] | np.ndarray,
        day_idx: np.ndarray,
        maturity_day_idx: np.ndarray,
        first_day_k: int,
        mkt_feat_avail_ns: np.ndarray,
        decision_at_ns: np.ndarray,
    ) -> MarketDriftHead:
        self._assert_plus5s_causal(mkt_feat_avail_ns, decision_at_ns, "fit")
        strict_limit = int(first_day_k) - self.purge_days
        d_arr = np.asarray(day_idx, dtype=np.int64)
        m_arr = np.asarray(maturity_day_idx, dtype=np.int64)
        if np.any(d_arr >= strict_limit) or np.any(m_arr >= strict_limit):
            raise CausalLeakageError(
                f"MarketDriftHead.fit 泄漏：样本越过 first_day_k - purge_days ({strict_limit})"
            )

        X_arr = np.asarray(mkt_X, dtype=np.float64)
        if X_arr.ndim == 1:
            X_arr = X_arr[:, None]
        y_arr = np.asarray(mkt_ret_h_bp, dtype=np.float64)
        b_arr = np.asarray([str(b) for b in benchmark_id], dtype=object)

        self._models = {}
        for b_id in sorted(set(b_arr.tolist())):
            bm = (b_arr == b_id) & np.isfinite(y_arr)
            n_b = int(np.sum(bm))
            p = X_arr.shape[1]
            if n_b < 5:
                v0 = np.zeros((p + 1, p + 1), dtype=np.float64)
                v0[0, 0] = self.default_se_bp ** 2
                self._models[b_id] = (
                    np.zeros(p + 1, dtype=np.float64),
                    v0,
                    np.zeros(p, dtype=np.float64),
                    np.ones(p, dtype=np.float64),
                )
                continue
            Xb = X_arr[bm]
            yb = y_arr[bm]
            db = d_arr[bm]

            med = np.array([float(np.nanmedian(Xb[:, j])) if np.isfinite(Xb[:, j]).any() else 0.0 for j in range(p)])
            Xf = np.where(np.isfinite(Xb), Xb, med[None, :])
            sd = np.std(Xf, axis=0)
            sd = np.where(sd > 1e-8, sd, 1.0)
            Z = np.clip((Xf - med[None, :]) / sd[None, :], -5.0, 5.0)
            Zt = np.column_stack([np.ones(n_b, dtype=np.float64), Z])

            # 仅对斜率项施加 Ridge 惩罚，不对截距项施加惩罚
            A = Zt.T @ Zt
            A[0, 0] += 1e-12
            for j in range(1, p + 1):
                A[j, j] += self.ridge_alpha
            A_inv = np.linalg.pinv(A, rcond=1e-10)
            theta = A_inv @ (Zt.T @ yb)
            resid = yb - Zt @ theta

            # Liang-Zeger 按日聚类三明治协方差：常态 bar 保持紧致，极端外推 bar 随杠杆自动放宽 SE
            u_d, inv = np.unique(db, return_inverse=True)
            G = len(u_d)
            if G >= 3:
                meat = np.zeros((p + 1, p + 1), dtype=np.float64)
                for g in range(G):
                    gm = inv == g
                    ug = Zt[gm].T @ resid[gm]
                    meat += np.outer(ug, ug)
                V_cov = (float(G) / float(G - 1)) * (A_inv @ meat @ A_inv)
                V_cov = 0.5 * (V_cov + V_cov.T)
            else:
                s2 = float(np.var(resid, ddof=1)) if len(resid) > 1 else (self.default_se_bp ** 2)
                V_cov = s2 * (A_inv @ (Zt.T @ Zt) @ A_inv)
                V_cov = 0.5 * (V_cov + V_cov.T)
            self._models[b_id] = (theta, V_cov, med, sd)
        return self

    def predict(
        self,
        *,
        mkt_X: np.ndarray,
        benchmark_id: Sequence[str] | np.ndarray,
        mkt_feat_avail_ns: np.ndarray,
        decision_at_ns: np.ndarray,
    ) -> MarketDriftPrediction:
        self._assert_plus5s_causal(mkt_feat_avail_ns, decision_at_ns, "predict")
        X_arr = np.asarray(mkt_X, dtype=np.float64)
        if X_arr.ndim == 1:
            X_arr = X_arr[:, None]
        n = X_arr.shape[0]
        b_arr = np.asarray([str(b) for b in benchmark_id], dtype=object)

        mu = np.zeros(n, dtype=np.float64)
        se = np.full(n, self.default_se_bp, dtype=np.float64)
        for b_id in set(b_arr.tolist()):
            bm = b_arr == b_id
            model = self._models.get(b_id)
            if model is None:
                continue
            theta, V_cov, med, sd = model
            Xb = X_arr[bm]
            Xf = np.where(np.isfinite(Xb), Xb, med[None, :])
            Z = np.clip((Xf - med[None, :]) / sd[None, :], -5.0, 5.0)
            Zt = np.column_stack([np.ones(len(Xb), dtype=np.float64), Z])
            mu[bm] = Zt @ theta
            var_i = np.einsum("ij,jk,ik->i", Zt, V_cov, Zt)
            se[bm] = np.sqrt(np.maximum(0.0, var_i))

        lcb = mu - self.lcb_z * se
        ucb = mu + self.lcb_z * se
        if np.any(lcb > mu + 1e-12) or np.any(mu > ucb + 1e-12):
            raise RuntimeError("MarketDriftHead 置信区间排序违约")
        return MarketDriftPrediction(
            mkt_drift_bp=mu,
            mkt_drift_lcb_bp=lcb,
            mkt_drift_ucb_bp=ucb,
            mkt_drift_se_bp=se,
        )


# =============================================================================
# 三、双侧带符号对称净 Beta 漂移公式（非配对单腿）
# =============================================================================

def compute_symmetric_gross_edge_lcb(
    *,
    resid_edge_lcb_bp: np.ndarray,
    beta_h: np.ndarray,
    mkt_drift_lcb_bp: np.ndarray,
    mkt_drift_ucb_bp: np.ndarray,
    side: Sequence[str] | np.ndarray,
) -> np.ndarray:
    """P2 双侧带符号对称净 Beta 漂移头（独立单腿）：
    - buy 先腿：resid_edge_lcb_bp + beta_h * mkt_drift_lcb_bp（若 beta_h<0 则取最差端）
    - sell 先腿：resid_edge_lcb_bp - beta_h * mkt_drift_ucb_bp（若 beta_h<0 则取最差端）
    """
    r_lcb = np.asarray(resid_edge_lcb_bp, dtype=np.float64)
    bh = np.asarray(beta_h, dtype=np.float64)
    d_lcb = np.asarray(mkt_drift_lcb_bp, dtype=np.float64)
    d_ucb = np.asarray(mkt_drift_ucb_bp, dtype=np.float64)
    s_arr = np.asarray([str(s).strip().lower() for s in side], dtype=object)

    if any(a.shape != r_lcb.shape for a in (bh, d_lcb, d_ucb, s_arr)):
        raise ValueError("compute_symmetric_gross_edge_lcb 输入数组形状不一致")
    if np.any(d_lcb > d_ucb + 1e-12):
        raise ValueError("mkt_drift_lcb_bp 不能大于 mkt_drift_ucb_bp")
    bad_side = set(s_arr.tolist()) - {"buy", "sell"}
    if bad_side:
        raise ValueError(f"非法方向取值: {bad_side}")

    buy_contrib = np.minimum(bh * d_lcb, bh * d_ucb)
    sell_contrib = np.minimum(-bh * d_ucb, -bh * d_lcb)
    return np.where(s_arr == "buy", r_lcb + buy_contrib, r_lcb + sell_contrib)


# =============================================================================
# 四、U4 同刻配对：仅对未配平残余净 Beta 名义敞口施加漂移惩罚
# =============================================================================

@dataclass(frozen=True)
class U4NetBetaPairCandidate:
    row_idx: int
    date: str
    decision_at_ns: int
    code: str
    benchmark_id: str
    side: str
    order_rmb: float
    beta_h: float
    resid_edge_lcb_bp: float
    cost_ucb_bp: float
    mkt_drift_bp: float
    mkt_drift_lcb_bp: float
    mkt_drift_ucb_bp: float

    @property
    def beta_notional_rmb(self) -> float:
        return self.beta_h * self.order_rmb

    @property
    def edge_minus_cost_lcb_bp(self) -> float:
        return self.resid_edge_lcb_bp - self.cost_ucb_bp


def _portfolio_residual_drift_rmb(
    selected: Sequence[U4NetBetaPairCandidate],
) -> tuple[float, dict[str, dict[str, float]], dict[int, float]]:
    """计算配对集合的残余净 Beta 漂移金额 (RMB)，并精确分摊至未配平超额侧各单 (bp)。

    已配平对冲敞口 min(B_beta, S_beta) 绝对零漂移惩罚，杜绝重复扣减！
    """
    by_bm: dict[str, list[U4NetBetaPairCandidate]] = {}
    for it in selected:
        by_bm.setdefault(it.benchmark_id, []).append(it)

    tot_drift_rmb = 0.0
    bm_stats: dict[str, dict[str, float]] = {}
    per_row_drift_bp: dict[int, float] = {}

    for bm, items in by_bm.items():
        buys = [x for x in items if x.side == "buy"]
        sells = [x for x in items if x.side == "sell"]
        b_bv = sum(x.beta_notional_rmb for x in buys)
        s_bv = sum(x.beta_notional_rmb for x in sells)
        matched_bv = min(b_bv, s_bv)
        net_bv = b_bv - s_bv

        # 同基准取保守区间包络
        d_lcb = min(x.mkt_drift_lcb_bp for x in items)
        d_ucb = max(x.mkt_drift_ucb_bp for x in items)

        if net_bv > 1e-12:
            bm_drift_rmb = net_bv * d_lcb * 1e-4
            # 超额买侧按 beta_h * order_rmb 比例分摊残余漂移（卖侧及已配平买侧分摊占比 = net_bv / b_bv）
            ratio = net_bv / max(b_bv, 1e-12)
            for x in buys:
                per_row_drift_bp[x.row_idx] = ratio * x.beta_h * d_lcb
            for x in sells:
                per_row_drift_bp[x.row_idx] = 0.0
        elif net_bv < -1e-12:
            bm_drift_rmb = net_bv * d_ucb * 1e-4  # net_bv < 0，故相当于 -|net_bv| * d_ucb
            ratio = (-net_bv) / max(s_bv, 1e-12)
            for x in sells:
                per_row_drift_bp[x.row_idx] = -ratio * x.beta_h * d_ucb
            for x in buys:
                per_row_drift_bp[x.row_idx] = 0.0
        else:
            bm_drift_rmb = 0.0
            for x in items:
                per_row_drift_bp[x.row_idx] = 0.0

        tot_drift_rmb += bm_drift_rmb
        bm_stats[bm] = {
            "buy_beta_notional_rmb": float(b_bv),
            "sell_beta_notional_rmb": float(s_bv),
            "matched_hedged_beta_notional_rmb": float(matched_bv),
            "unpaired_net_beta_notional_rmb": float(net_bv),
            "mkt_drift_lcb_bp": float(d_lcb),
            "mkt_drift_ucb_bp": float(d_ucb),
            "residual_drift_rmb": float(bm_drift_rmb),
        }

    return tot_drift_rmb, bm_stats, per_row_drift_bp


def select_u4_paired_with_net_beta_drift(
    candidates: Sequence[U4NetBetaPairCandidate],
    *,
    beta_imbalance_tol_ratio: float = 0.25,
    require_two_sided: bool = True,
) -> tuple[list[int], dict[int, float], dict[int, float], dict[str, Any]]:
    """在单截点 (date, decision_at_ns) 内按残余净 Beta 漂移筛选配对前缀。

    返回:
    - selected_row_indices: 获放行的 candidate.row_idx 列表
    - gross_edge_lcb_bp_map: row_idx -> resid_edge_lcb_bp + allocated_residual_drift_bp
    - net_edge_lcb_bp_map: row_idx -> gross_edge_lcb_bp - cost_ucb_bp
    - audit: 含 matched_hedged_beta_notional_rmb、unpaired_net_beta_notional_rmb、
             residual_drift_rmb、portfolio_net_lcb_rmb 与 conservation_err_rmb (< 1e-9)
    """
    if not candidates:
        empty_audit = {
            "total_cutoffs_seen": 0,
            "released_cutoffs": 0,
            "selected_count": 0,
            "selected_buy_count": 0,
            "selected_sell_count": 0,
            "buy_beta_notional_rmb": 0.0,
            "sell_beta_notional_rmb": 0.0,
            "matched_hedged_beta_notional_rmb": 0.0,
            "unpaired_net_beta_notional_rmb": 0.0,
            "residual_drift_rmb": 0.0,
            "portfolio_net_lcb_rmb": 0.0,
            "conservation_err_rmb": 0.0,
            "by_benchmark": {},
        }
        return [], {}, {}, empty_audit

    by_cutoff: dict[tuple[str, int], list[U4NetBetaPairCandidate]] = {}
    for c in candidates:
        if c.order_rmb <= 0.0 or c.beta_h <= 0.0:
            continue
        if c.side not in ("buy", "sell"):
            raise ValueError(f"非法方向: {c.side!r}")
        by_cutoff.setdefault((c.date, int(c.decision_at_ns)), []).append(c)

    sel_all_idx: list[int] = []
    gross_map: dict[int, float] = {}
    net_map: dict[int, float] = {}
    released_cutoffs = 0
    tot_b_bv = 0.0
    tot_s_bv = 0.0
    tot_match_bv = 0.0
    tot_net_bv = 0.0
    tot_drift_rmb = 0.0
    tot_port_rmb = 0.0
    tot_buy_cnt = 0
    tot_sell_cnt = 0
    agg_bm: dict[str, dict[str, float]] = {}

    for _ckey in sorted(by_cutoff):
        group = by_cutoff[_ckey]
        buys = sorted(
            [x for x in group if x.side == "buy"],
            key=lambda x: (-x.edge_minus_cost_lcb_bp, x.code, x.row_idx),
        )
        sells = sorted(
            [x for x in group if x.side == "sell"],
            key=lambda x: (-x.edge_minus_cost_lcb_bp, x.code, x.row_idx),
        )
        if require_two_sided and (not buys or not sells):
            continue

        # 贪心构建配平前缀，择取组合净 LCB 金额严格 > 0 且最大的合法子集
        sel_b: list[U4NetBetaPairCandidate] = []
        sel_s: list[U4NetBetaPairCandidate] = []
        pb, ps = 0, 0
        best_prefix: list[U4NetBetaPairCandidate] = []
        best_net_rmb = 0.0
        best_drift_rmb = 0.0
        best_bm_stats: dict[str, dict[str, float]] = {}
        best_drift_bp_map: dict[int, float] = {}

        def _try_record() -> None:
            nonlocal best_prefix, best_net_rmb, best_drift_rmb, best_bm_stats, best_drift_bp_map
            cur = [*sel_b, *sel_s]
            if not cur:
                return
            if require_two_sided and (not sel_b or not sel_s):
                return
            b_bv = sum(x.beta_notional_rmb for x in sel_b)
            s_bv = sum(x.beta_notional_rmb for x in sel_s)
            gross_bv = b_bv + s_bv
            if gross_bv <= 0.0:
                return
            if require_two_sided:
                max_t = max(x.beta_notional_rmb for x in cur)
                tol = min(max_t, float(beta_imbalance_tol_ratio) * gross_bv) + 1e-6
                if abs(b_bv - s_bv) > tol:
                    return
            base_rmb = sum(x.order_rmb * x.edge_minus_cost_lcb_bp * 1e-4 for x in cur)
            drift_rmb, bm_st, d_bp_map = _portfolio_residual_drift_rmb(cur)
            net_rmb = base_rmb + drift_rmb
            if net_rmb > best_net_rmb:
                best_prefix = list(cur)
                best_net_rmb = net_rmb
                best_drift_rmb = drift_rmb
                best_bm_stats = bm_st
                best_drift_bp_map = d_bp_map

        if buys and sells:
            sel_b.append(buys[0])
            sel_s.append(sells[0])
            pb, ps = 1, 1
            _try_record()
        elif not require_two_sided:
            if buys:
                sel_b.append(buys[0])
                pb = 1
            else:
                sel_s.append(sells[0])
                ps = 1
            _try_record()

        while pb < len(buys) or ps < len(sells):
            b_bv = sum(x.beta_notional_rmb for x in sel_b)
            s_bv = sum(x.beta_notional_rmb for x in sel_s)
            if b_bv < s_bv and pb < len(buys):
                cand = buys[pb]
                if abs((b_bv + cand.beta_notional_rmb) - s_bv) < abs(b_bv - s_bv):
                    sel_b.append(cand)
                    pb += 1
                    _try_record()
                    continue
            elif s_bv < b_bv and ps < len(sells):
                cand = sells[ps]
                if abs(b_bv - (s_bv + cand.beta_notional_rmb)) < abs(b_bv - s_bv):
                    sel_s.append(cand)
                    ps += 1
                    _try_record()
                    continue
            if pb < len(buys) and ps < len(sells):
                sel_b.append(buys[pb])
                sel_s.append(sells[ps])
                pb += 1
                ps += 1
                _try_record()
            elif not require_two_sided and pb < len(buys):
                sel_b.append(buys[pb])
                pb += 1
                _try_record()
            elif not require_two_sided and ps < len(sells):
                sel_s.append(sells[ps])
                ps += 1
                _try_record()
            else:
                break

        if not best_prefix:
            continue
        released_cutoffs += 1
        tot_drift_rmb += best_drift_rmb
        tot_port_rmb += best_net_rmb
        for x in best_prefix:
            alloc_d_bp = best_drift_bp_map[x.row_idx]
            g_lcb = x.resid_edge_lcb_bp + alloc_d_bp
            n_lcb = g_lcb - x.cost_ucb_bp
            sel_all_idx.append(x.row_idx)
            gross_map[x.row_idx] = float(g_lcb)
            net_map[x.row_idx] = float(n_lcb)
            if x.side == "buy":
                tot_buy_cnt += 1
            else:
                tot_sell_cnt += 1

        for bm, st in best_bm_stats.items():
            tot_b_bv += st["buy_beta_notional_rmb"]
            tot_s_bv += st["sell_beta_notional_rmb"]
            tot_match_bv += st["matched_hedged_beta_notional_rmb"]
            tot_net_bv += st["unpaired_net_beta_notional_rmb"]
            cur_agg = agg_bm.setdefault(
                bm,
                {
                    "buy_beta_notional_rmb": 0.0,
                    "sell_beta_notional_rmb": 0.0,
                    "matched_hedged_beta_notional_rmb": 0.0,
                    "unpaired_net_beta_notional_rmb": 0.0,
                    "residual_drift_rmb": 0.0,
                },
            )
            for k_f in cur_agg:
                cur_agg[k_f] += st[k_f]

    # 精确校验分摊守恒：sum(V_i * net_edge_lcb_bp_i * 1e-4) == portfolio_net_lcb_rmb
    cand_by_row = {x.row_idx: x for x in candidates}
    recomp_rmb = sum(cand_by_row[r].order_rmb * net_map[r] * 1e-4 for r in sel_all_idx)
    cons_err = abs(recomp_rmb - tot_port_rmb)
    cons_tol_rmb = max(1e-6, min_safe_float64_eps(max(1.0, abs(tot_port_rmb)), 64.0))
    if cons_err > cons_tol_rmb:
        raise RuntimeError(f"U4 残余净 Beta 漂移分摊守恒失败: err={cons_err:.3e}, tol={cons_tol_rmb:.3e}")

    audit = {
        "total_cutoffs_seen": len(by_cutoff),
        "released_cutoffs": released_cutoffs,
        "selected_count": len(sel_all_idx),
        "selected_buy_count": tot_buy_cnt,
        "selected_sell_count": tot_sell_cnt,
        "buy_beta_notional_rmb": float(tot_b_bv),
        "sell_beta_notional_rmb": float(tot_s_bv),
        "matched_hedged_beta_notional_rmb": float(tot_match_bv),
        "unpaired_net_beta_notional_rmb": float(tot_net_bv),
        "residual_drift_rmb": float(tot_drift_rmb),
        "portfolio_net_lcb_rmb": float(tot_port_rmb),
        "conservation_err_rmb": float(cons_err),
        "by_benchmark": agg_bm,
    }
    assert_zero_security_codes(audit)
    return sel_all_idx, gross_map, net_map, audit
