"""研发线 A：因子代数解绑、20 日同槽股性/惊奇度分解与独立卖先力竭因子库。"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping, Sequence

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
