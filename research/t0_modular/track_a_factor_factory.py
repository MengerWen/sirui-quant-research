"""研发线 A：因子代数解绑、20 日同槽股性/惊奇度分解与独立卖先力竭因子库。"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Sequence

import numpy as np


@dataclass(frozen=True)
class UnboundFactorResult:
    features: np.ndarray
    names: tuple[str, ...]
    metadata: dict[str, int]


def unbind_multiplicative_factors(
    anchor_col: np.ndarray,
    product_cols: Mapping[str, np.ndarray],
    *,
    eps: float = 1e-6,
) -> UnboundFactorResult:
    """代数解绑 F_k = F_anchor * z_k 型乘积耦合因子，还原独立因子 z_k 并保留原始交互。"""
    a = np.asarray(anchor_col, dtype=np.float64)
    safe_a = np.where(np.isfinite(a) & (np.abs(a) >= eps), a, np.nan)
    cols: list[np.ndarray] = []
    names: list[str] = []
    for k in sorted(product_cols.keys()):
        raw = np.asarray(product_cols[k], dtype=np.float64)
        zk = np.where(np.isfinite(safe_a) & np.isfinite(raw), raw / safe_a, np.nan)
        # 稳健裁剪极端除数毛刺
        zk = np.clip(zk, -20.0, 20.0)
        cols.append(zk.astype(np.float32))
        names.append(f"unbound__{k}")
        cols.append(np.asarray(raw, dtype=np.float32))
        names.append(f"raw__{k}")
    mat = np.column_stack(cols) if cols else np.empty((len(a), 0), dtype=np.float32)
    return UnboundFactorResult(features=mat, names=tuple(names), metadata={"n_pairs": len(product_cols)})


def decompose_trait_and_surprise(
    values: np.ndarray,
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    slot_idx: np.ndarray,
    *,
    lookback_days: int = 20,
    min_hist_days: int = 5,
) -> tuple[np.ndarray, np.ndarray]:
    """严格因果（<= T-1）按过去 20 日同槽均值分解为（长期股性 Trait, 当日惊奇度 Surprise）。"""
    v = np.asarray(values, dtype=np.float64)
    d = np.asarray(day_idx, dtype=np.int64)
    c = np.asarray(code_idx, dtype=np.int64)
    s = np.asarray(slot_idx, dtype=np.int64)
    n = len(v)
    trait = np.full(n, np.nan, dtype=np.float64)
    surprise = np.full(n, np.nan, dtype=np.float64)
    if n == 0:
        return trait, surprise

    d_uniq, d_inv = np.unique(d, return_inverse=True)
    # 兼容任意整数槽号：通过复合键唯一映射到稠密分组索引 0..G-1
    s_span = max(1, int(np.max(s) - np.min(s)) + 1)
    s_off = int(np.min(s))
    grp_key = c * (s_span + 1) + (s - s_off)
    g_uniq, g_inv = np.unique(grp_key, return_inverse=True)
    n_d = len(d_uniq)
    n_g = len(g_uniq)

    fin = np.isfinite(v)
    if not np.any(fin):
        return trait, surprise

    day_sum = np.zeros((n_d, n_g), dtype=np.float64)
    day_cnt = np.zeros((n_d, n_g), dtype=np.int32)
    np.add.at(day_sum, (d_inv[fin], g_inv[fin]), v[fin])
    np.add.at(day_cnt, (d_inv[fin], g_inv[fin]), 1)

    p_sum = np.zeros((n_d + 1, n_g), dtype=np.float64)
    p_cnt = np.zeros((n_d + 1, n_g), dtype=np.int32)
    np.cumsum(day_sum, axis=0, out=p_sum[1:])
    np.cumsum(day_cnt, axis=0, out=p_cnt[1:])

    lo_idx = np.searchsorted(d_uniq, d_uniq - int(lookback_days), side="left")
    win_cnt = p_cnt[d_inv, g_inv] - p_cnt[lo_idx[d_inv], g_inv]
    win_sum = p_sum[d_inv, g_inv] - p_sum[lo_idx[d_inv], g_inv]
    ok = win_cnt >= int(min_hist_days)
    trait[ok] = win_sum[ok] / win_cnt[ok]
    ok_sur = ok & fin
    surprise[ok_sur] = v[ok_sur] - trait[ok_sur]
    return trait, surprise


def compute_causal_stock_slot_sigma_bp(
    seg0_ret_bp: np.ndarray,
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    slot_idx: np.ndarray,
    board_id: np.ndarray,
    *,
    lookback_days: int = 20,
    shrink_k: float = 5.0,
) -> np.ndarray:
    """严格因果（< T）计算过去 20 日同槽个股波动率 RMS，并向同板块同槽先验做经验贝叶斯收缩。"""
    r = np.asarray(seg0_ret_bp, dtype=np.float64)
    d = np.asarray(day_idx, dtype=np.int64)
    c = np.asarray(code_idx, dtype=np.int64)
    s = np.asarray(slot_idx, dtype=np.int64)
    b = np.asarray(board_id, dtype=np.int64)
    n = len(r)
    if n == 0:
        return np.empty(0, dtype=np.float64)

    default_prior = np.where((b == 1) | (b == 3), 85.0, 50.0)
    fin = np.isfinite(r)
    sq = np.where(fin, np.clip(r, -500.0, 500.0) ** 2, 0.0)

    d_uniq, d_inv = np.unique(d, return_inverse=True)
    n_d = len(d_uniq)
    lo_idx = np.searchsorted(d_uniq, d_uniq - int(lookback_days), side="left")

    s_span = max(1, int(np.max(s) - np.min(s)) + 1)
    s_off = int(np.min(s))

    # 板块-槽先验 RMS（< T）
    bs_key = b * (s_span + 1) + (s - s_off)
    bs_uniq, bs_inv = np.unique(bs_key, return_inverse=True)
    n_bs = len(bs_uniq)
    bs_sq = np.zeros((n_d, n_bs), dtype=np.float64)
    bs_cnt = np.zeros((n_d, n_bs), dtype=np.int32)
    np.add.at(bs_sq, (d_inv[fin], bs_inv[fin]), sq[fin])
    np.add.at(bs_cnt, (d_inv[fin], bs_inv[fin]), 1)
    p_bs_sq = np.zeros((n_d + 1, n_bs), dtype=np.float64)
    p_bs_cnt = np.zeros((n_d + 1, n_bs), dtype=np.int32)
    np.cumsum(bs_sq, axis=0, out=p_bs_sq[1:])
    np.cumsum(bs_cnt, axis=0, out=p_bs_cnt[1:])
    w_bs_cnt = p_bs_cnt[d_inv, bs_inv] - p_bs_cnt[lo_idx[d_inv], bs_inv]
    w_bs_sq = p_bs_sq[d_inv, bs_inv] - p_bs_sq[lo_idx[d_inv], bs_inv]
    board_rms = np.where(w_bs_cnt >= 10, np.sqrt(np.maximum(0.0, w_bs_sq / np.maximum(1, w_bs_cnt))), default_prior)

    # 个股-槽 RMS（< T）
    cs_key = c * (s_span + 1) + (s - s_off)
    cs_uniq, cs_inv = np.unique(cs_key, return_inverse=True)
    n_cs = len(cs_uniq)
    cs_sq = np.zeros((n_d, n_cs), dtype=np.float64)
    cs_cnt = np.zeros((n_d, n_cs), dtype=np.int32)
    np.add.at(cs_sq, (d_inv[fin], cs_inv[fin]), sq[fin])
    np.add.at(cs_cnt, (d_inv[fin], cs_inv[fin]), 1)
    p_cs_sq = np.zeros((n_d + 1, n_cs), dtype=np.float64)
    p_cs_cnt = np.zeros((n_d + 1, n_cs), dtype=np.int32)
    np.cumsum(cs_sq, axis=0, out=p_cs_sq[1:])
    np.cumsum(cs_cnt, axis=0, out=p_cs_cnt[1:])
    w_cs_cnt = (p_cs_cnt[d_inv, cs_inv] - p_cs_cnt[lo_idx[d_inv], cs_inv]).astype(np.float64)
    w_cs_sq = p_cs_sq[d_inv, cs_inv] - p_cs_sq[lo_idx[d_inv], cs_inv]
    stock_rms = np.where(w_cs_cnt > 0, np.sqrt(np.maximum(0.0, w_cs_sq / np.maximum(1.0, w_cs_cnt))), board_rms)

    shrunk = (w_cs_cnt * stock_rms + float(shrink_k) * board_rms) / (w_cs_cnt + float(shrink_k))
    return np.clip(shrunk, 8.0, 250.0)


def compute_call_auction_two_seg_divergence(
    px_0915: np.ndarray,
    px_0920: np.ndarray,
    px_0925: np.ndarray,
    prev_close: np.ndarray,
    unmatched_buy_qty: np.ndarray,
    unmatched_sell_qty: np.ndarray,
) -> dict[str, np.ndarray]:
    """集合竞价两段背离：09:15-09:20 可撤诱多/诱空 vs 09:20-09:25 不可撤锁单净失衡。"""
    pc = np.where(np.asarray(prev_close, dtype=np.float64) > 0, np.asarray(prev_close, dtype=np.float64), np.nan)
    seg1_bp = ((np.asarray(px_0920, dtype=np.float64) - np.asarray(px_0915, dtype=np.float64)) / pc) * 1e4
    seg2_bp = ((np.asarray(px_0925, dtype=np.float64) - np.asarray(px_0920, dtype=np.float64)) / pc) * 1e4
    div_bp = seg2_bp - seg1_bp
    ub = np.asarray(unmatched_buy_qty, dtype=np.float64)
    us = np.asarray(unmatched_sell_qty, dtype=np.float64)
    imb = (ub - us) / np.maximum(1.0, ub + us)
    return {
        "auc_seg1_drift_bp": seg1_bp,
        "auc_seg2_drift_bp": seg2_bp,
        "auc_two_seg_div_bp": div_bp,
        "auc_0925_unmatched_imb": imb,
    }


def compute_overnight_resid_gap_reversion(
    open_gap_bp: np.ndarray,
    industry_gap_bp: np.ndarray,
) -> np.ndarray:
    """隔夜行业残差跳空（配被动入场捕过度反应回归）。"""
    return -(np.asarray(open_gap_bp, dtype=np.float64) - np.asarray(industry_gap_bp, dtype=np.float64))


def compute_impact_elasticity_and_cage_asym(
    signed_order_flow_rmb: np.ndarray,
    mid_return_bp: np.ndarray,
    bid_cage_2pct_depth_rmb: np.ndarray,
    ask_cage_2pct_depth_rmb: np.ndarray,
    *,
    min_flow_rmb: float = 100_000.0,
) -> dict[str, np.ndarray]:
    """条件冲击弹性（冰山吸筹/买盘枯竭识别）与注册制 ±2% 价格笼子厚薄非对称。"""
    fl = np.asarray(signed_order_flow_rmb, dtype=np.float64)
    ret = np.asarray(mid_return_bp, dtype=np.float64)
    # 单位百万元净主动流推升的 bp 数；大负流但跌不动（弹性低）提示冰山托盘吸筹
    abs_fl_m = np.maximum(min_flow_rmb, np.abs(fl)) / 1e6
    elasticity = np.where(np.abs(fl) >= min_flow_rmb, np.abs(ret) / abs_fl_m, np.nan)
    bd = np.maximum(0.0, np.asarray(bid_cage_2pct_depth_rmb, dtype=np.float64))
    ad = np.maximum(0.0, np.asarray(ask_cage_2pct_depth_rmb, dtype=np.float64))
    cage_asym = (bd - ad) / np.maximum(1.0, bd + ad)
    return {
        "impact_elasticity_bp_per_1m": np.clip(elasticity, 0.0, 200.0),
        "price_cage_2pct_depth_asym": cage_asym,
    }


def compute_sell_exhaustion_score_with_limit_ban(
    *,
    upper_wick_ratio: np.ndarray,
    retest_fail_count: np.ndarray,
    large_buy_decay: np.ndarray,
    sector_limit_up_breadth_drop: np.ndarray,
    mid_px: np.ndarray,
    limit_up_px: np.ndarray,
    min_dist_to_limit_up_bp: float = 150.0,
) -> tuple[np.ndarray, np.ndarray]:
    """独立卖先“买盘力竭”综合分与近涨停硬禁区掩码（严防逼空封板踏空尾损 D_-）。"""
    uw = np.nan_to_num(np.asarray(upper_wick_ratio, dtype=np.float64), nan=0.0)
    rf = np.nan_to_num(np.asarray(retest_fail_count, dtype=np.float64), nan=0.0)
    lbd = np.nan_to_num(np.asarray(large_buy_decay, dtype=np.float64), nan=0.0)
    br = np.nan_to_num(np.asarray(sector_limit_up_breadth_drop, dtype=np.float64), nan=0.0)
    score = 0.30 * uw + 0.25 * rf + 0.25 * lbd + 0.20 * br

    mp = np.asarray(mid_px, dtype=np.float64)
    lu = np.asarray(limit_up_px, dtype=np.float64)
    dist_lu_bp = np.where(np.isfinite(mp) & (mp > 0) & np.isfinite(lu), ((lu - mp) / mp) * 1e4, -1.0)
    # 距离涨停小于 150 bp（1.5%）一律禁止开卖先空头
    ban_mask = dist_lu_bp < float(min_dist_to_limit_up_bp)
    return score, ban_mask


def evaluate_coverage_curve(
    scores: np.ndarray,
    realized_gross_bp: np.ndarray,
    cost_bp: np.ndarray,
    day_idx: np.ndarray,
    *,
    coverages: Sequence[float] = (0.01, 0.02, 0.05, 0.10, 0.15, 0.20),
    equity_rmb: float = 100_000_000.0,
    notional_per_trade_rmb: float = 30_000.0,
) -> list[dict[str, float]]:
    """输出 Top 1% -> 20% 覆盖率收益曲线（区分单笔均值与整户日累计总净利）。"""
    s = np.asarray(scores, dtype=np.float64)
    g = np.asarray(realized_gross_bp, dtype=np.float64)
    c = np.asarray(cost_bp, dtype=np.float64)
    d = np.asarray(day_idx, dtype=np.int64)
    uniq_days = np.unique(d)
    n_days = max(1, len(uniq_days))
    rows: list[dict[str, float]] = []
    for cov in coverages:
        sel_idx = []
        for dv in uniq_days:
            m = np.flatnonzero((d == dv) & np.isfinite(s) & np.isfinite(g) & np.isfinite(c))
            if len(m) == 0:
                continue
            k = max(1, int(math.ceil(len(m) * float(cov))))
            top_local = np.argsort(-s[m], kind="mergesort")[:k]
            sel_idx.append(m[top_local])
        if not sel_idx:
            continue
        pick = np.concatenate(sel_idx)
        net_trade = g[pick] - c[pick]
        tot_acct_bp = float(np.sum(net_trade * (notional_per_trade_rmb / equity_rmb)))
        rows.append(
            {
                "coverage_pct": float(cov * 100.0),
                "trades_total": float(len(pick)),
                "trades_per_day": float(len(pick) / n_days),
                "mean_gross_bp": float(np.mean(g[pick])),
                "mean_cost_bp": float(np.mean(c[pick])),
                "mean_net_trade_bp": float(np.mean(net_trade)),
                "daily_total_net_bp": float(tot_acct_bp / n_days),
            }
        )
    return rows


# ---------------------------------------------------------------------------
# 研发线 A（wangly 独立全开发期）扩展算子：
# 1) 双侧 F54 共享窗口状态 float32 安全解绑 + 冲突 fail-closed 审计
# 2) F27 多机制拆分 + F54..F57 家族层次 + 买卖方向性微结构合成
# 3) SZSE-full683 严格 <= 09:35:00 与 <= T-1 因果特征及 20 日股性/惊奇度
# 4) 严格同分母 Top 1%->20% 覆盖率收益曲线（累计/边际/HAC/分季/守恒断言）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UnboundDualSideResult:
    features: np.ndarray
    names: tuple[str, ...]
    audit: dict[str, Any]


@dataclass(frozen=True)
class NamedFeatureMatrix:
    features: np.ndarray
    names: tuple[str, ...]
    metadata: dict[str, Any]


def unbind_dual_side_window_states(
    f54_buy: np.ndarray,
    f54_sell: np.ndarray,
    product_pairs: Mapping[str, tuple[np.ndarray, np.ndarray]],
    *,
    eps: float = 1e-6,
    rtol: float = 1e-3,
    atol: float = 1e-4,
    clip_abs: float = 20.0,
) -> UnboundDualSideResult:
    """对双侧共享窗口状态 F_k(side) = F54(side) * z_k 执行 float32 安全代数解绑。

    选绝对值更大的有效分母反解 z_k；双侧均有效时做一致性核验，冲突项 fail-closed 置 NaN，
    并同步输出逐列可观测掩码（0.0/1.0）及汇总审计计数。
    """
    ab = np.asarray(f54_buy, dtype=np.float64)
    a_s = np.asarray(f54_sell, dtype=np.float64)
    n = len(ab)
    if len(a_s) != n:
        raise ValueError(f"f54_buy ({n}) 与 f54_sell ({len(a_s)}) 长度不一致")

    cols: list[np.ndarray] = []
    names: list[str] = []
    per_state: dict[str, dict[str, Any]] = {}
    tot_double = 0
    tot_single = 0
    tot_conflict = 0
    tot_unid = 0

    for k in sorted(product_pairs.keys()):
        raw_b, raw_s = product_pairs[k]
        pb = np.asarray(raw_b, dtype=np.float64)
        ps = np.asarray(raw_s, dtype=np.float64)
        if len(pb) != n or len(ps) != n:
            raise ValueError(f"状态 {k} 乘积列长度与 F54 不一致")

        gb = np.isfinite(pb) & np.isfinite(ab) & (np.abs(ab) >= float(eps))
        gs = np.isfinite(ps) & np.isfinite(a_s) & (np.abs(a_s) >= float(eps))
        zb = np.full(n, np.nan, dtype=np.float64)
        zs = np.full(n, np.nan, dtype=np.float64)
        np.divide(pb, ab, out=zb, where=gb)
        np.divide(ps, a_s, out=zs, where=gs)

        both = gb & gs
        conflict = np.zeros(n, dtype=bool)
        max_diff_all = 0.0
        p99_diff_all = 0.0
        max_diff_ok = 0.0
        if np.any(both):
            diffs = np.abs(zb[both] - zs[both])
            tols = float(rtol) * np.maximum(np.abs(zb[both]), np.abs(zs[both])) + float(atol)
            bad_both = diffs > tols
            conflict[both] = bad_both
            max_diff_all = float(np.max(diffs))
            p99_diff_all = float(np.quantile(diffs, 0.99))
            if np.any(~bad_both):
                max_diff_ok = float(np.max(diffs[~bad_both]))

        use_buy = gb & ((~gs) | (np.abs(ab) >= np.abs(a_s)))
        use_sell = gs & (~use_buy)
        z_out = np.full(n, np.nan, dtype=np.float64)
        z_out[use_buy] = zb[use_buy]
        z_out[use_sell] = zs[use_sell]
        z_out[conflict] = np.nan
        valid_out = np.isfinite(z_out)
        z_out[valid_out] = np.clip(z_out[valid_out], -float(clip_abs), float(clip_abs))

        n_double = int(np.sum(both & (~conflict)))
        n_single = int(np.sum((gb ^ gs) & valid_out))
        n_conf = int(np.sum(conflict))
        n_unid = int(n - n_double - n_single - n_conf)
        tot_double += n_double
        tot_single += n_single
        tot_conflict += n_conf
        tot_unid += n_unid

        cols.append(z_out.astype(np.float32))
        names.append(f"unbound__z_{k}")
        cols.append(valid_out.astype(np.float32))
        names.append(f"unbound__z_{k}_present")
        per_state[k] = {
            "double_support": n_double,
            "single_support": n_single,
            "conflict": n_conf,
            "unidentified": n_unid,
            "recovered": n_double + n_single,
            "recovery_rate": float((n_double + n_single) / max(1, n)),
            "max_abs_diff_all_both": max_diff_all,
            "max_abs_diff_consistent": max_diff_ok,
            "p99_abs_diff": p99_diff_all,
        }

    both_f54_zero = int(np.sum((np.isfinite(ab) & (ab == 0.0)) & (np.isfinite(a_s) & (a_s == 0.0))))
    both_f54_nan = int(np.sum((~np.isfinite(ab)) & (~np.isfinite(a_s))))
    mat = np.column_stack(cols) if cols else np.empty((n, 0), dtype=np.float32)
    return UnboundDualSideResult(
        features=mat,
        names=tuple(names),
        audit={
            "n_rows": int(n),
            "n_states": int(len(product_pairs)),
            "both_f54_zero_rows": both_f54_zero,
            "both_f54_nan_rows": both_f54_nan,
            "total_double_support": tot_double,
            "total_single_support": tot_single,
            "total_conflict": tot_conflict,
            "total_unidentified": tot_unid,
            "total_recovered": tot_double + tot_single,
            "per_state": per_state,
        },
    )


def _daily_centered_rank(values: np.ndarray, day_slices: Sequence[np.ndarray]) -> np.ndarray:
    """按交易日将有限值映射为中心化均匀秩 (-0.5, 0.5)，缺失值保留 NaN。"""
    from scipy.stats import rankdata

    x = np.asarray(values, dtype=np.float64)
    out = np.full(len(x), np.nan, dtype=np.float64)
    for idx in day_slices:
        sub = x[idx]
        fin = np.isfinite(sub)
        cnt = int(np.sum(fin))
        if cnt < 2:
            continue
        vals = sub[fin]
        if float(np.max(vals) - np.min(vals)) <= 1e-12:
            out[idx[fin]] = 0.0
            continue
        out[idx[fin]] = (rankdata(vals, method="average") - 0.5) / float(cnt) - 0.5
    return out


def _daily_zscore(values: np.ndarray, day_slices: Sequence[np.ndarray], *, clip_abs: float = 6.0) -> np.ndarray:
    """按交易日计算横截面 z 分数（仅用有限值，缺失保留 NaN）。"""
    x = np.asarray(values, dtype=np.float64)
    out = np.full(len(x), np.nan, dtype=np.float64)
    for idx in day_slices:
        sub = x[idx]
        fin = np.isfinite(sub)
        cnt = int(np.sum(fin))
        if cnt < 2:
            continue
        vals = sub[fin]
        sd = float(np.std(vals))
        if sd <= 1e-12:
            out[idx[fin]] = 0.0
            continue
        out[idx[fin]] = np.clip((vals - float(np.mean(vals))) / sd, -float(clip_abs), float(clip_abs))
    return out


def _daily_ols_residual(
    y: np.ndarray,
    x_cols: Sequence[np.ndarray],
    day_slices: Sequence[np.ndarray],
) -> np.ndarray:
    """按交易日对 [1, x_cols] 做横截面 OLS 取残差，仅在全有限行上估计与输出。"""
    yv = np.asarray(y, dtype=np.float64)
    xm = np.column_stack([np.asarray(c, dtype=np.float64) for c in x_cols])
    out = np.full(len(yv), np.nan, dtype=np.float64)
    for idx in day_slices:
        ys = yv[idx]
        xs = xm[idx]
        ok = np.isfinite(ys) & np.all(np.isfinite(xs), axis=1)
        if int(np.sum(ok)) < xs.shape[1] + 5:
            continue
        design = np.column_stack([np.ones(int(np.sum(ok)), dtype=np.float64), xs[ok]])
        coef, *_ = np.linalg.lstsq(design, ys[ok], rcond=1e-10)
        out[idx[ok]] = ys[ok] - design @ coef
    return out


def _build_day_slices(day_idx: np.ndarray) -> tuple[np.ndarray, list[np.ndarray]]:
    d = np.asarray(day_idx, dtype=np.int64)
    if len(d) == 0:
        return np.empty(0, dtype=np.int64), []
    order = np.argsort(d, kind="mergesort")
    ds = d[order]
    ch = np.flatnonzero(ds[1:] != ds[:-1]) + 1 if len(ds) > 1 else np.empty(0, dtype=np.intp)
    starts = np.r_[0, ch]
    stops = np.r_[ch, len(ds)]
    uniq_d = ds[starts]
    slices = [order[st:sp] for st, sp in zip(starts.tolist(), stops.tolist())]
    return uniq_d, slices


def build_f27_and_mechanism_splits(
    raw_x: np.ndarray,
    col_names: Sequence[str],
    *,
    day_idx: np.ndarray,
) -> NamedFeatureMatrix:
    """拆分 F27 混合评分机制、F54..F57 家族层次及买卖方向性微结构复合因子（严格 <= 09:35:00）。"""
    x = np.asarray(raw_x, dtype=np.float32)
    n = x.shape[0]
    names_list = [str(c) for c in col_names]
    if x.shape[1] != len(names_list):
        raise ValueError(f"raw_x 列数 ({x.shape[1]}) 与 col_names ({len(names_list)}) 不一致")

    _uniq_d, day_slices = _build_day_slices(day_idx)

    def _find_col(substr: str, side_tag: str | None = None) -> np.ndarray | None:
        for i, c in enumerate(names_list):
            if substr in c and (side_tag is None or side_tag in c):
                return x[:, i].astype(np.float64, copy=False)
        return None

    def _rank_mean(arrays: Sequence[np.ndarray]) -> np.ndarray:
        if not arrays:
            return np.full(n, np.nan, dtype=np.float64)
        acc = np.zeros(n, dtype=np.float64)
        cnt = np.zeros(n, dtype=np.int32)
        for arr in arrays:
            rk = _daily_centered_rank(arr, day_slices)
            fin = np.isfinite(rk)
            acc[fin] += rk[fin]
            cnt[fin] += 1
        return np.where(cnt > 0, acc / np.maximum(cnt, 1), np.nan)

    feat_cols: list[np.ndarray] = []
    feat_names: list[str] = []

    def _add(nm: str, arr: np.ndarray) -> None:
        feat_names.append(nm)
        feat_cols.append(np.asarray(arr, dtype=np.float32))

    # 1. F27 多机制拆分（状态响应驱动 vs 完成度驱动 vs 相对 F26/F54 纯残差）
    f27_b = _find_col("f27_childseq_c__", "__side_buy__")
    f27_s = _find_col("f27_childseq_c__", "__side_sell__")
    f26_b = _find_col("f26_aggburst_c__", "__side_buy__")
    f26_s = _find_col("f26_aggburst_c__", "__side_sell__")
    f54_b = _find_col("f54_algo_union_strength__", "__side_buy__")
    f54_s = _find_col("f54_algo_union_strength__", "__side_sell__")

    if f27_b is not None and f27_s is not None:
        _add("f27_asym_buy_minus_sell", f27_b - f27_s)
        _add("f27_total_buy_plus_sell", f27_b + f27_s)

    state_subs = (
        "f41_reactive_c__",
        "f44_deplete_c__",
        "f46_imbflip_c__",
        "f47_voljump_c__",
        "f118_withdraw_spread_widening__",
    )
    for side, side_tag, f27_v, f26_v, f54_v in (
        ("buy", "__side_buy__", f27_b, f26_b, f54_b),
        ("sell", "__side_sell__", f27_s, f26_s, f54_s),
    ):
        if f27_v is None:
            continue
        if f54_v is not None:
            cond = np.where(
                np.isfinite(f27_v) & np.isfinite(f54_v),
                np.clip(f27_v / (np.maximum(0.0, f54_v) + 1e-4), -20.0, 20.0),
                np.nan,
            )
            _add(f"f27_cond_f54_{side}", cond)
        if f26_v is not None:
            ratio = np.where(
                np.isfinite(f27_v) & np.isfinite(f26_v),
                np.log((np.maximum(0.0, f27_v) + 1e-4) / (np.maximum(0.0, f26_v) + 1e-4)),
                np.nan,
            )
            _add(f"f27_vs_f26_ratio_{side}", ratio)
            _add(f"f27_minus_f26_{side}", f27_v - f26_v)
        st_arrs = [a for sub in state_subs if (a := _find_col(sub, side_tag)) is not None]
        if st_arrs:
            st_proxy = _rank_mean(st_arrs)
            _add(f"f27_state_resp_proxy_{side}", st_proxy)
            _add(f"f27_state_driven_{side}", f27_v * np.clip(st_proxy + 0.5, 0.0, 1.0))
        f37_v = _find_col("f37_complete_c__", side_tag)
        if f37_v is not None:
            rk_37 = _daily_centered_rank(f37_v, day_slices)
            _add(f"f27_completion_driven_{side}", f27_v * np.clip(rk_37 + 0.5, 0.0, 1.0))
        reg_cols = [c for c in (f26_v, f54_v) if c is not None]
        if reg_cols:
            _add(f"f27_pure_resid_{side}", _daily_ols_residual(f27_v, reg_cols, day_slices))

    # 2. F54..F57 家族层次代数拆分
    for side, side_tag in (("buy", "__side_buy__"), ("sell", "__side_sell__")):
        c54 = _find_col("f54_algo_union_strength__", side_tag)
        c55 = _find_col("f55_algo_family_breadth__", side_tag)
        c56 = _find_col("f56_algo_second_strongest_family__", side_tag)
        c57 = _find_col("f57_algo_third_strongest_family__", side_tag)
        if c54 is not None and c55 is not None and c56 is not None and c57 is not None:
            _add(f"weakest_family_{side}", 4.0 * c55 - c54 - c56 - c57)
        if c54 is not None and c56 is not None:
            _add(f"family_dominance_gap_{side}", c54 - c56)
        if c56 is not None and c57 is not None:
            _add(f"family_mid_gap_{side}", c56 - c57)
    if f54_b is not None and f54_s is not None:
        _add("f54_asym_buy_minus_sell", f54_b - f54_s)
        _add("f54_total_buy_plus_sell", f54_b + f54_s)

    # 3. 方向性买卖微结构复合：主动扫单减被动做市、撤单相位核能量、盘口深度匹配
    taker_diffs: list[np.ndarray] = []
    for sub, sgn in (
        ("f133_directional_taker_net__", 1.0),
        ("f108_taker_multilevel_sweep__", 1.0),
        ("f106_taker_aggressive__", 1.0),
        ("f107_taker_depth_consuming__", 1.0),
        ("f131_maker_minus_taker__", -1.0),
    ):
        cb = _find_col(sub, "__side_buy__")
        cs = _find_col(sub, "__side_sell__")
        if cb is not None and cs is not None:
            taker_diffs.append(sgn * (cb - cs))
    f110 = _find_col("f110_taker_buy_pressure__")
    f111 = _find_col("f111_taker_sell_pressure__")
    if f110 is not None and f111 is not None:
        taker_diffs.append(f110 - f111)
    if taker_diffs:
        _add("dir_taker_sweep_minus_maker", _rank_mean(taker_diffs))

    cph_diffs: list[np.ndarray] = []
    for c_i, cname in enumerate(names_list):
        if cname.startswith("cancel_buy__cph"):
            mate = "cancel_sell__" + cname[len("cancel_buy__") :]
            if mate in names_list:
                m_i = names_list.index(mate)
                cph_diffs.append(x[:, c_i].astype(np.float64) - x[:, m_i].astype(np.float64))
    for sub in ("f04_fastcancel_1s_c__", "f04_fastcancel_3s_c__", "f121_cancel_impact_signed_250ms__", "f132_refill_minus_withdrawal__"):
        cb = _find_col(sub, "__side_buy__")
        cs = _find_col(sub, "__side_sell__")
        if cb is not None and cs is not None:
            cph_diffs.append(cb - cs)
    if cph_diffs:
        _add("dir_cancel_phase_impact", _rank_mean(cph_diffs))

    dm_diffs: list[np.ndarray] = []
    dm_sums: list[np.ndarray] = []
    for k in range(1, 13):
        cb = _find_col(f"depth__dm{k:02d}_", "_buy")
        cs = _find_col(f"depth__dm{k:02d}_", "_sell")
        if cb is not None and cs is not None:
            dm_diffs.append(cb - cs)
            dm_sums.append(cb + cs)
    if dm_diffs:
        _add("depth_match_asym_level", _rank_mean(dm_diffs))
        _add("depth_match_total_level", _rank_mean(dm_sums))
        if len(dm_diffs) >= 2:
            half = len(dm_diffs) // 2
            _add("depth_match_asym_slope", _rank_mean(dm_diffs[half:]) - _rank_mean(dm_diffs[:half]))

    mat = np.column_stack(feat_cols) if feat_cols else np.empty((n, 0), dtype=np.float32)
    return NamedFeatureMatrix(
        features=mat,
        names=tuple(feat_names),
        metadata={
            "n_features": int(mat.shape[1]),
            "n_taker_components": int(len(taker_diffs)),
            "n_cph_components": int(len(cph_diffs)),
            "n_dm_pairs": int(len(dm_diffs)),
        },
    )


def extract_full683_causal_features(
    counts_0930_0935: np.ndarray,
    counts_tail_end: np.ndarray | None,
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    cutoffs_labels: Sequence[str],
    *,
    lookback_days: int = 20,
    min_hist_days: int = 5,
) -> NamedFeatureMatrix:
    """从 SZSE-full683 88 截点×4 通道累计计数提取严格 <= 09:35:00 与 <= T-1 因果特征。

    物理因果锁：
    - 当日特征仅切片读取 cutoffs[0..5] (09:30..09:35)，严禁读取当日任何 >= 09:36 计数；
    - 全天收尾画像仅使用严格上一交易日 (T-1) 同股票的 (14:30, 15:00) 累计计数；
    - 20 日同槽股性/惊奇度与市场量能同步代理严格以 <= T-1 历史作基准。
    """
    lbls = tuple(str(c) for c in cutoffs_labels)
    if len(lbls) < 6 or lbls[:6] != ("09:30", "09:31", "09:32", "09:33", "09:34", "09:35"):
        raise ValueError(f"full683 前 6 个截点标签必须严格为 09:30..09:35，收到: {lbls[:6]}")

    c_raw = np.asarray(counts_0930_0935, dtype=np.float64)
    if c_raw.ndim != 3 or c_raw.shape[1] < 6 or c_raw.shape[2] != 4:
        raise ValueError(f"counts_0930_0935 形状非法: {c_raw.shape}")
    n = c_raw.shape[0]
    d = np.asarray(day_idx, dtype=np.int64)
    c_id = np.asarray(code_idx, dtype=np.int64)
    if len(d) != n or len(c_id) != n:
        raise ValueError("day_idx/code_idx 与 counts 行数不一致")

    # 严格切片 <= 09:35:00（丢弃当日 09:36..15:00）
    early = c_raw[:, :6, :]
    valid_early = np.all(np.isfinite(early), axis=(1, 2)) & np.all(early >= 0.0, axis=(1, 2))
    diffs = np.diff(early, axis=1)  # [N, 5, 4] for 09:31..09:35
    valid_early = valid_early & np.all(diffs >= 0.0, axis=(1, 2))
    cum5 = np.where(valid_early[:, None], early[:, 5, :], np.nan)  # [N, 4]
    d1 = np.where(valid_early[:, None], diffs[:, 0, :], np.nan)
    d5 = np.where(valid_early[:, None], diffs[:, 4, :], np.nan)
    diffs_ok = np.where(valid_early[:, None, None], diffs, np.nan)

    # 确定收盘与 14:30 计数 [N, 2, 4]（仅允许供 T+1 读取，绝不写入当日特征！）
    tail_arr: np.ndarray | None = None
    if counts_tail_end is not None:
        ta = np.asarray(counts_tail_end, dtype=np.float64)
        if ta.shape != (n, 2, 4):
            raise ValueError(f"counts_tail_end 形状须为 {(n, 2, 4)}，收到 {ta.shape}")
        tail_arr = ta
    elif c_raw.shape[1] >= 88 and "14:30" in lbls and "15:00" in lbls:
        idx_1430 = lbls.index("14:30")
        idx_1500 = lbls.index("15:00")
        tail_arr = c_raw[:, [idx_1430, idx_1500], :]

    def _safe_ratio(num: np.ndarray, den: np.ndarray, *, eps_den: float = 1.0) -> np.ndarray:
        return np.where(
            np.isfinite(num) & np.isfinite(den) & (den >= eps_den),
            num / np.where(den >= eps_den, den, 1.0),
            np.nan,
        )

    cols: dict[str, np.ndarray] = {}
    cols["f683_log_order_0935"] = np.log1p(cum5[:, 0])
    cols["f683_log_trade_0935"] = np.log1p(cum5[:, 1])
    cols["f683_log_cancel_0935"] = np.log1p(cum5[:, 2])
    cols["f683_log_csub1s_0935"] = np.log1p(cum5[:, 3])

    cols["f683_cancel_to_order_0935"] = np.clip(_safe_ratio(cum5[:, 2], cum5[:, 0]), 0.0, 5.0)
    cols["f683_trade_to_order_0935"] = np.clip(_safe_ratio(cum5[:, 1], cum5[:, 0]), 0.0, 5.0)
    cols["f683_csub1s_to_cancel_0935"] = np.clip(_safe_ratio(cum5[:, 3], np.maximum(cum5[:, 2], 1.0)), 0.0, 500.0)
    cols["f683_csub1s_to_order_0935"] = np.clip(_safe_ratio(cum5[:, 3], cum5[:, 0]), 0.0, 200.0)

    cols["f683_order_frontload_m1"] = _safe_ratio(d1[:, 0], cum5[:, 0] + 1.0)
    cols["f683_trade_frontload_m1"] = _safe_ratio(d1[:, 1], cum5[:, 1] + 1.0)
    cols["f683_cancel_frontload_m1"] = _safe_ratio(d1[:, 2], cum5[:, 2] + 1.0)

    cols["f683_order_accel_m5_vs_m1"] = np.log1p(d5[:, 0]) - np.log1p(d1[:, 0])
    cols["f683_trade_accel_m5_vs_m1"] = np.log1p(d5[:, 1]) - np.log1p(d1[:, 1])
    cols["f683_cancel_accel_m5_vs_m1"] = np.log1p(d5[:, 2]) - np.log1p(d1[:, 2])
    cols["f683_csub1s_accel_m5_vs_m1"] = np.log1p(d5[:, 3]) - np.log1p(d1[:, 3])

    cols["f683_cancel_ratio_m5_minus_m1"] = np.clip(
        _safe_ratio(d5[:, 2], d5[:, 0]) - _safe_ratio(d1[:, 2], d1[:, 0]), -5.0, 5.0
    )
    cols["f683_trade_ratio_m5_minus_m1"] = np.clip(
        _safe_ratio(d5[:, 1], d5[:, 0]) - _safe_ratio(d1[:, 1], d1[:, 0]), -5.0, 5.0
    )

    t_centered = np.array([-2.0, -1.0, 0.0, 1.0, 2.0], dtype=np.float64)
    w_slope = t_centered / float(np.dot(t_centered, t_centered))
    log_diffs = np.log1p(diffs_ok)
    cols["f683_order_slope_5m"] = log_diffs[:, :, 0] @ w_slope
    cols["f683_trade_slope_5m"] = log_diffs[:, :, 1] @ w_slope
    cols["f683_cancel_slope_5m"] = log_diffs[:, :, 2] @ w_slope

    # 严格滞后 T-1 全天收尾画像（避免当日未来 14:30/15:00 泄漏）
    uniq_d, day_slices = _build_day_slices(d)
    prev_open5m_share_trade = np.full(n, np.nan, dtype=np.float64)
    prev_c2o_full = np.full(n, np.nan, dtype=np.float64)
    prev_tail30m_order_share = np.full(n, np.nan, dtype=np.float64)
    open5m_vs_prev_trade_shock = np.full(n, np.nan, dtype=np.float64)

    if tail_arr is not None and len(uniq_d) > 1:
        c_1430 = tail_arr[:, 0, :]
        c_1500 = tail_arr[:, 1, :]
        prev_cache: dict[int, tuple[float, float, float, float]] = {}
        # 遍历严格升序交易日：先用上一日 prev_cache 填当日特征，再把当日终值写入 next_cache
        for idx_d in day_slices:
            c_sub = c_id[idx_d]
            if prev_cache:
                for loc_i, gi in enumerate(idx_d.tolist()):
                    rec = prev_cache.get(int(c_sub[loc_i]))
                    if rec is None:
                        continue
                    p_tr_open5m, p_tr_full, p_c2o, p_tail30 = rec
                    if p_tr_full >= 1.0:
                        prev_open5m_share_trade[gi] = p_tr_open5m / p_tr_full
                        if np.isfinite(cum5[gi, 1]):
                            open5m_vs_prev_trade_shock[gi] = math.log1p(cum5[gi, 1]) - math.log1p(p_tr_full / 48.0)
                    prev_c2o_full[gi] = p_c2o
                    prev_tail30m_order_share[gi] = p_tail30
            next_cache: dict[int, tuple[float, float, float, float]] = {}
            for loc_i, gi in enumerate(idx_d.tolist()):
                ord_f = c_1500[gi, 0]
                tr_f = c_1500[gi, 1]
                can_f = c_1500[gi, 2]
                ord_1430 = c_1430[gi, 0]
                tr_o5 = cum5[gi, 1]
                if not (np.isfinite(ord_f) and ord_f >= 1.0 and np.isfinite(tr_f) and np.isfinite(can_f) and np.isfinite(ord_1430)):
                    continue
                p_c2o = float(np.clip(can_f / ord_f, 0.0, 5.0))
                p_tail30 = float(np.clip((ord_f - ord_1430) / ord_f, 0.0, 1.0))
                p_tr_o5 = float(tr_o5) if np.isfinite(tr_o5) else float("nan")
                next_cache[int(c_sub[loc_i])] = (p_tr_o5, float(tr_f), p_c2o, p_tail30)
            prev_cache = next_cache

    cols["f683_prev1d_open5m_share_trade"] = prev_open5m_share_trade
    cols["f683_prev1d_cancel_to_order_full"] = prev_c2o_full
    cols["f683_prev1d_tail30m_order_share"] = prev_tail30m_order_share
    cols["f683_open5m_vs_prev1d_trade_shock"] = open5m_vs_prev_trade_shock

    # 6 项核心通道日截面 z 分数 -> 严格 <= T-1 过去 20 日股性(Trait)与当日惊奇度(Surprise)
    zeros_slot = np.zeros(n, dtype=np.int64)
    core_keys = (
        "f683_log_order_0935",
        "f683_log_trade_0935",
        "f683_cancel_to_order_0935",
        "f683_trade_to_order_0935",
        "f683_log_csub1s_0935",
        "f683_trade_accel_m5_vs_m1",
    )
    sur_log_trade = np.full(n, np.nan, dtype=np.float64)
    for ck in core_keys:
        z_ck = _daily_zscore(cols[ck], day_slices)
        tr_ck, sur_ck = decompose_trait_and_surprise(
            z_ck, d, c_id, zeros_slot, lookback_days=int(lookback_days), min_hist_days=int(min_hist_days)
        )
        cols[f"trait20__{ck}"] = tr_ck
        cols[f"sur20__{ck}"] = sur_ck
        if ck == "f683_log_trade_0935":
            sur_log_trade = sur_ck

    # 市场 09:30..09:35 成交量同步代理（当日全市场 09:35 中位数相对严格 < T 过去 20 日均值）
    mkt_med_tr = np.full(len(uniq_d), np.nan, dtype=np.float64)
    raw_log_tr = cols["f683_log_trade_0935"]
    for pos, idx_d in enumerate(day_slices):
        sub_t = raw_log_tr[idx_d]
        if np.any(np.isfinite(sub_t)):
            mkt_med_tr[pos] = float(np.nanmedian(sub_t))
    mkt_surge_by_pos = np.full(len(uniq_d), np.nan, dtype=np.float64)
    for pos in range(len(uniq_d)):
        lo = max(0, pos - int(lookback_days))
        hist = mkt_med_tr[lo:pos]
        hist = hist[np.isfinite(hist)]
        if len(hist) >= int(min_hist_days) and np.isfinite(mkt_med_tr[pos]):
            mkt_surge_by_pos[pos] = mkt_med_tr[pos] - float(np.mean(hist))
    d_pos = np.searchsorted(uniq_d, d)
    mkt_surge_row = np.where(d_pos < len(uniq_d), mkt_surge_by_pos[np.minimum(d_pos, max(0, len(uniq_d) - 1))], np.nan)
    cols["f683_mkt_vol_sync_proxy"] = np.clip(sur_log_trade * np.tanh(mkt_surge_row), -10.0, 10.0)

    ordered_names = tuple(cols.keys())
    mat = np.column_stack([cols[nm].astype(np.float32) for nm in ordered_names]) if ordered_names else np.empty((n, 0), dtype=np.float32)
    return NamedFeatureMatrix(
        features=mat,
        names=ordered_names,
        metadata={
            "n_features": int(mat.shape[1]),
            "valid_early_rows": int(np.sum(valid_early)),
            "total_rows": int(n),
            "cutoff_slice_used_for_day_t": list(lbls[:6]),
        },
    )


def _quarter_tag(date_str: str) -> str:
    return f"{date_str[:4]}Q{(int(date_str[5:7]) - 1) // 3 + 1}"


def evaluate_coverage_curve_full(
    scores: np.ndarray,
    gross_resid_bp: np.ndarray,
    gross_raw_bp: np.ndarray,
    cost_bp: np.ndarray,
    day_idx: np.ndarray,
    date_strs: Sequence[str],
    *,
    coverages: Sequence[float] = (0.01, 0.02, 0.05, 0.10, 0.15, 0.20),
    equity_rmb: float = 100_000_000.0,
    notional_per_trade_rmb: float = 50_000.0,
    baseline_daily_net_by_cov: Mapping[str, np.ndarray] | None = None,
    side_sign: float = 1.0,
    hac_lag: int = 5,
) -> tuple[list[dict[str, Any]], dict[str, np.ndarray], dict[str, Any]]:
    """在严格共同合格分母上计算 Top 1%->20% 覆盖率累计与边际收益曲线、HAC 与分季一致性。

    缺失或非有限预测分强制置 -inf 排至末尾，绝不从当日合格股票分母 N_d 中剔除，
    确保各实验臂在同一覆盖率档位选中完全相同的笔数，并执行严格守恒断言。
    """
    from .m2_pure_prediction import compute_newey_west_se

    s_raw = np.asarray(scores, dtype=np.float64)
    g_res = np.asarray(gross_resid_bp, dtype=np.float64)
    g_raw = np.asarray(gross_raw_bp, dtype=np.float64)
    c_bp = np.asarray(cost_bp, dtype=np.float64)
    d = np.asarray(day_idx, dtype=np.int64)
    cov_sorted = tuple(sorted(float(c) for c in coverages))
    if not cov_sorted or any((c <= 0.0 or c > 1.0) for c in cov_sorted):
        raise ValueError(f"coverages 必须位于 (0, 1]，收到: {coverages}")

    dir_s = float(side_sign) * s_raw
    label_ok = np.isfinite(g_res) & np.isfinite(g_raw) & np.isfinite(c_bp)
    uniq_d, raw_slices = _build_day_slices(d)
    day_entries: list[tuple[int, str, np.ndarray, np.ndarray]] = []
    for dv, sl in zip(uniq_d.tolist(), raw_slices):
        ok_sl = sl[label_ok[sl]]
        if len(ok_sl) == 0:
            continue
        ds = str(date_strs[int(dv)])[:10]
        rank_key = np.where(np.isfinite(dir_s[ok_sl]), dir_s[ok_sl], -np.inf)
        ord_loc = np.argsort(-rank_key, kind="mergesort")
        day_entries.append((int(dv), ds, ok_sl[ord_loc], rank_key[ord_loc]))

    n_days = len(day_entries)
    if n_days == 0:
        return [], {}, {"n_days": 0, "eligible_stock_days_total": 0, "passed": False}

    elig_total = int(sum(len(e[2]) for e in day_entries))
    scale = float(notional_per_trade_rmb) / float(equity_rmb)
    eval_dates = [e[1] for e in day_entries]
    quarters = sorted({_quarter_tag(ds) for ds in eval_dates})
    q_to_pos = {q: np.array([_quarter_tag(ds) == q for ds in eval_dates], dtype=bool) for q in quarters}

    rows: list[dict[str, Any]] = []
    daily_net_map: dict[str, np.ndarray] = {}
    prev_k_by_day = [0] * n_days
    prev_cov = 0.0
    sum_marg_trades = 0
    sum_marg_daily_net = 0.0
    max_acct_ident_err = 0.0
    max_band_ident_err = 0.0

    for cov in cov_sorted:
        cov_key = f"{cov * 100.0:g}%"
        band_key = f"{prev_cov * 100.0:g}%->{cov * 100.0:g}%"
        daily_net = np.zeros(n_days, dtype=np.float64)
        daily_gross_res = np.zeros(n_days, dtype=np.float64)
        daily_gross_raw = np.zeros(n_days, dtype=np.float64)
        daily_cost = np.zeros(n_days, dtype=np.float64)
        daily_k = np.zeros(n_days, dtype=np.int64)
        daily_marg_net = np.zeros(n_days, dtype=np.float64)
        daily_marg_gross = np.zeros(n_days, dtype=np.float64)
        daily_marg_k = np.zeros(n_days, dtype=np.int64)

        tot_res_sum = 0.0
        tot_raw_sum = 0.0
        tot_cost_sum = 0.0
        tot_net_sum = 0.0
        tot_missing_sel = 0
        marg_res_sum = 0.0
        marg_net_sum = 0.0

        for i_d, (_dv, _ds, ordered_idx, ordered_key) in enumerate(day_entries):
            n_elig_d = len(ordered_idx)
            k_d = max(1, min(n_elig_d, int(math.ceil(n_elig_d * cov))))
            k_prev = prev_k_by_day[i_d]
            pick = ordered_idx[:k_d]
            tot_missing_sel += int(np.sum(~np.isfinite(ordered_key[:k_d])))
            gr_d = g_res[pick]
            graw_d = g_raw[pick]
            co_d = c_bp[pick]
            nt_d = gr_d - co_d

            daily_k[i_d] = k_d
            s_gr = float(np.sum(gr_d))
            s_graw = float(np.sum(graw_d))
            s_co = float(np.sum(co_d))
            s_nt = float(np.sum(nt_d))
            tot_res_sum += s_gr
            tot_raw_sum += s_graw
            tot_cost_sum += s_co
            tot_net_sum += s_nt
            daily_gross_res[i_d] = s_gr * scale
            daily_gross_raw[i_d] = s_graw * scale
            daily_cost[i_d] = s_co * scale
            daily_net[i_d] = s_nt * scale

            if k_d > k_prev:
                mpick = ordered_idx[k_prev:k_d]
                mgr = float(np.sum(g_res[mpick]))
                mnt = float(np.sum(g_res[mpick] - c_bp[mpick]))
                daily_marg_k[i_d] = k_d - k_prev
                daily_marg_gross[i_d] = mgr * scale
                daily_marg_net[i_d] = mnt * scale
                marg_res_sum += mgr
                marg_net_sum += mnt
            prev_k_by_day[i_d] = k_d

        trades_tot = int(np.sum(daily_k))
        marg_trades_tot = int(np.sum(daily_marg_k))
        trades_per_day = float(trades_tot / n_days)
        mean_gr = float(tot_res_sum / max(1, trades_tot))
        mean_graw = float(tot_raw_sum / max(1, trades_tot))
        mean_co = float(tot_cost_sum / max(1, trades_tot))
        mean_nt = float(tot_net_sum / max(1, trades_tot))
        daily_gross_acct_bp = float(np.mean(daily_gross_res))
        daily_total_net_bp = float(np.mean(daily_net))
        marg_daily_net_bp = float(np.mean(daily_marg_net))

        # 守恒断言 1：整户日累计净利 == 日均笔数 × 单笔均净利 × 名义/权益
        err_acct = abs(daily_total_net_bp - trades_per_day * mean_nt * scale)
        max_acct_ident_err = max(max_acct_ident_err, err_acct)
        if err_acct >= 1e-8:
            raise AssertionError(f"覆盖率 {cov_key} 整户净利守恒失败: err={err_acct}")

        # 守恒断言 2：累计分档笔数与净利严格等于边际分档之和
        sum_marg_trades += marg_trades_tot
        sum_marg_daily_net += marg_daily_net_bp
        err_band = abs(sum_marg_daily_net - daily_total_net_bp)
        max_band_ident_err = max(max_band_ident_err, err_band)
        if sum_marg_trades != trades_tot:
            raise AssertionError(f"覆盖率 {cov_key} 分档笔数不守恒: {sum_marg_trades} != {trades_tot}")
        if err_band >= 1e-8:
            raise AssertionError(f"覆盖率 {cov_key} 分档净利不守恒: err={err_band}")

        hac_se = float(compute_newey_west_se(daily_net, max_lag=min(int(hac_lag), max(1, n_days - 1)))) if n_days >= 2 else float("nan")
        hac_t = (daily_total_net_bp / hac_se) if (math.isfinite(hac_se) and hac_se > 0.0) else 0.0

        q_net_map = {q: float(np.mean(daily_net[q_to_pos[q]])) for q in quarters}
        q_gross_map = {q: float(np.mean(daily_gross_res[q_to_pos[q]])) for q in quarters}
        pos_q_net = int(sum(1 for v in q_net_map.values() if v > 0.0))

        row: dict[str, Any] = {
            "coverage_pct": float(round(cov * 100.0, 2)),
            "band": band_key,
            "n_days": int(n_days),
            "eligible_stock_days_total": elig_total,
            "trades_total": trades_tot,
            "trades_per_day": float(round(trades_per_day, 4)),
            "missing_score_selected_count": tot_missing_sel,
            "mean_gross_resid_bp": float(round(mean_gr, 4)),
            "mean_gross_raw_bp": float(round(mean_graw, 4)),
            "mean_cost_bp": float(round(mean_co, 4)),
            "mean_net_trade_bp": float(round(mean_nt, 4)),
            "daily_gross_acct_bp": float(round(daily_gross_acct_bp, 5)),
            "daily_total_net_bp": float(round(daily_total_net_bp, 5)),
            "hac_se_bp": float(round(hac_se, 5)) if math.isfinite(hac_se) else None,
            "hac_t_stat": float(round(hac_t, 4)),
            "marginal_trades_total": marg_trades_tot,
            "marginal_gross_resid_bp": float(round(marg_res_sum / max(1, marg_trades_tot), 4)),
            "marginal_net_trade_bp": float(round(marg_net_sum / max(1, marg_trades_tot), 4)),
            "marginal_daily_total_net_bp": float(round(marg_daily_net_bp, 5)),
            "quarterly_daily_total_net_bp": {q: float(round(v, 5)) for q, v in q_net_map.items()},
            "quarterly_gross_resid_bp": {q: float(round(v, 5)) for q, v in q_gross_map.items()},
            "positive_quarters_net": pos_q_net,
            "total_quarters": int(len(quarters)),
        }

        if baseline_daily_net_by_cov is not None and cov_key in baseline_daily_net_by_cov:
            base_arr = np.asarray(baseline_daily_net_by_cov[cov_key], dtype=np.float64)
            if len(base_arr) != n_days:
                raise ValueError(f"基线序列长度不一致 ({cov_key}): {len(base_arr)} != {n_days}")
            diff = daily_net - base_arr
            d_mean = float(np.mean(diff))
            d_se = float(compute_newey_west_se(diff, max_lag=min(int(hac_lag), max(1, n_days - 1)))) if n_days >= 2 else float("nan")
            d_t = (d_mean / d_se) if (math.isfinite(d_se) and d_se > 0.0) else 0.0
            qd_map = {q: float(np.mean(diff[q_to_pos[q]])) for q in quarters}
            row["delta_daily_total_net_bp"] = float(round(d_mean, 5))
            row["delta_hac_se_bp"] = float(round(d_se, 5)) if math.isfinite(d_se) else None
            row["delta_hac_t_stat"] = float(round(d_t, 4))
            row["delta_ci95_low_bp"] = float(round(d_mean - 1.96 * d_se, 5)) if math.isfinite(d_se) else None
            row["delta_ci95_high_bp"] = float(round(d_mean + 1.96 * d_se, 5)) if math.isfinite(d_se) else None
            row["quarterly_delta_vs_base_bp"] = {q: float(round(v, 5)) for q, v in qd_map.items()}
            row["positive_quarters_delta_vs_base"] = int(sum(1 for v in qd_map.values() if v > 0.0))
            row["quarter_signs_delta_vs_base"] = " / ".join(
                f"{q}:{'+' if v > 0 else ('-' if v < 0 else '0')}" for q, v in qd_map.items()
            )

        rows.append(row)
        daily_net_map[cov_key] = daily_net
        prev_cov = cov

    audit = {
        "n_days": int(n_days),
        "eligible_stock_days_total": elig_total,
        "max_acct_identity_err_bp": float(max_acct_ident_err),
        "max_band_telescoping_err_bp": float(max_band_ident_err),
        "trades_total_by_cov": {f"{r['coverage_pct']:g}%": int(r["trades_total"]) for r in rows},
        "passed": bool(max_acct_ident_err < 1e-8 and max_band_ident_err < 1e-8),
    }
    return rows, daily_net_map, audit
