"""阶段2至阶段4：多源正交残差因子、自然成本门槛与主动早退时钟、1亿本金合规资金结构寻优。

严格遵循开发期样本隔离 (2024-01-02..2025-09-30, 425日; 折外 2024-07-01..2025-09-30, 308日)
与成熟日因果过滤 (dates < fold_start 且 maturity < fold_start)，全程零数据库查询、零证券代码外泄。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import io
import json
import math
from pathlib import Path
import re

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from .execution import END, FEE_BP, START, dev
from .experiment import WINDOW_ORDER, _open_native_collection, settle_quote_windows
from .gates import OOF, _fit, _predict, folds, hac, rank_ic
from .inputs import calendar, membership, parquet, read_bytes
from .transform import Recipe

PRINCIPAL_RMB = 100_000_000.0
LABEL_CLIP_BP = 1500.0

FEATURES_2A = (
    "a_quote_cov",
    "a_max_gap_ratio",
    "a_log_depth_notional",
    "a_depth_vs_turnover",
    "a_book_notional_imb",
    "a_rel_spread_bp",
    "a_vwap_vs_mid_bp",
    "a_f54_cancel_asym",
)
FEATURES_2B = (
    "b_dist_up_bp",
    "b_dist_down_bp",
    "b_overnight_gap_bp",
    "b_first_min_drift_bp",
    "b_entry_vol_shock",
    "b_upside_exhaustion",
    "b_active_dump",
    "b_squeeze_hazard",
)
FEATURES_2C = (
    "c_prev_1d_ret_bp",
    "c_prev_5d_ret_bp",
    "c_prev_5d_vol_bp",
    "c_prev_intraday_bp",
    "c_prev_upper_shadow_bp",
    "c_log_circ_mcap",
    "c_ind_gap_bp",
    "c_idio_gap_bp",
    "c_idio_prev1d_bp",
    "c_fut_lead_diff_bp",
    "c_im_minus_if_bp",
    "c_mkt_gap_iqr_bp",
)
ALL_STAGE2_FEATURES = (*FEATURES_2A, *FEATURES_2B, *FEATURES_2C)
IDX_2A = list(range(0, len(FEATURES_2A)))
IDX_2B = list(range(len(FEATURES_2A), len(FEATURES_2A) + len(FEATURES_2B)))
IDX_2C = list(range(len(FEATURES_2A) + len(FEATURES_2B), len(ALL_STAGE2_FEATURES)))
IDX_2ABC = list(range(len(ALL_STAGE2_FEATURES)))


def summary_stats(x: np.ndarray, lag: int = 5) -> dict:
    arr = np.asarray(x, dtype=np.float64)
    h = hac(arr, lag=lag)
    std = float(arr.std(ddof=1)) if len(arr) > 1 else 0.0
    sharpe = float(arr.mean() / std * math.sqrt(252.0)) if std > 0 else 0.0
    ci95_low = float(h["mean"] - 1.96 * h["se"])
    ci95_high = float(h["mean"] + 1.96 * h["se"])
    cum = np.cumsum(arr)
    dd = float(np.max(np.maximum.accumulate(np.r_[0.0, cum]) - np.r_[0.0, cum]))
    return dict(
        n=int(h["n"]),
        mean=float(h["mean"]),
        se=float(h["se"]),
        t=None if h["t"] is None else float(h["t"]),
        ci95_low=ci95_low,
        ci95_high=ci95_high,
        sharpe=sharpe,
        win_rate=float(np.mean(arr > 0)),
        max_dd=dd,
    )


def barra_residualize_day(y_bp: np.ndarray, log_mcap: np.ndarray, ind_codes: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """横截面因果残差化：控制对数流通市值与事前申万一级行业哑变量，返回(行业均值, 特异残差)。"""
    n = len(y_bp)
    y = np.where(np.isfinite(y_bp), y_bp, 0.0)
    s = np.where(np.isfinite(log_mcap), log_mcap, np.nanmedian(log_mcap) if np.isfinite(log_mcap).any() else 0.0)
    s_std = float(np.std(s))
    s_z = (s - float(np.mean(s))) / s_std if s_std > 1e-9 else np.zeros(n, dtype=np.float64)

    uniq, inv, counts = np.unique(ind_codes, return_inverse=True, return_counts=True)
    sums = np.bincount(inv, weights=y, minlength=len(uniq))
    # 留一法行业均值，单股行业回退全市场均值
    mkt_mean = float(np.mean(y)) if n else 0.0
    loo_num = sums[inv] - y
    loo_den = counts[inv] - 1
    ind_mean = np.where(loo_den > 0, loo_num / np.maximum(loo_den, 1), mkt_mean)

    valid_inds = [k for k, cnt in enumerate(counts) if cnt >= 3]
    if len(valid_inds) > 1 and n > len(valid_inds) + 4:
        # 以最大行业为基准类构造满秩设计矩阵 [1, size_z, ind_dummies]
        ref_k = max(valid_inds, key=lambda k: counts[k])
        dummy_ks = [k for k in valid_inds if k != ref_k]
        design = np.empty((n, 2 + len(dummy_ks)), dtype=np.float64)
        design[:, 0] = 1.0
        design[:, 1] = s_z
        for col_i, k in enumerate(dummy_ks, start=2):
            design[:, col_i] = (inv == k).astype(np.float64)
        coef, *_ = np.linalg.lstsq(design, y, rcond=1e-8)
        resid = y - design @ coef
    else:
        design = np.column_stack((np.ones(n, dtype=np.float64), s_z))
        coef, *_ = np.linalg.lstsq(design, y, rcond=1e-8)
        resid = y - design @ coef
    return ind_mean, resid


def build_stage2_features_day(
    raw_x: np.ndarray,
    f54_pair: tuple[int, int],
    entry_q: dict[str, np.ndarray],
    l1_day: dict[str, np.ndarray],
    ind_codes: np.ndarray,
    pools: np.ndarray,
    fut_open_bp: dict[str, float],
) -> np.ndarray:
    """按单日截面构造 28 维严格因果 (<=09:31:00) 多源特征矩阵。"""
    n = len(raw_x)
    out = np.zeros((n, len(ALL_STAGE2_FEATURES)), dtype=np.float64)

    win_sec = np.maximum(entry_q["window_seconds"], 1.0)
    snap_cnt = np.maximum(entry_q["snapshot_count"], 0.0)
    max_gap = np.maximum(entry_q["max_gap_seconds"], 0.0)
    bid_px = entry_q["bid_mean"]
    ask_px = entry_q["ask_mean"]
    mid_px = 0.5 * (bid_px + ask_px)
    bid_not = np.maximum(np.nan_to_num(entry_q["bid_notional_mean"], nan=0.0), 0.0)
    ask_not = np.maximum(np.nan_to_num(entry_q["ask_notional_mean"], nan=0.0), 0.0)
    tot_not = bid_not + ask_not
    lag_amt = np.maximum(l1_day["lag_amount"], 0.0)
    per_min_lag = lag_amt / 240.0 + 1.0

    # 2A: LOCF 报价连续性、金额深度权重与撤单/注意力双侧非对称 (8列)
    out[:, 0] = np.clip(snap_cnt / win_sec, 0.0, 2.0)
    out[:, 1] = np.clip(max_gap / win_sec, 0.0, 1.0)
    out[:, 2] = np.log10(1.0 + tot_not)
    out[:, 3] = np.log10(1.0 + tot_not / per_min_lag)
    out[:, 4] = (bid_not - ask_not) / (tot_not + 1.0)
    out[:, 5] = np.clip(1e4 * (ask_px - bid_px) / np.maximum(mid_px, 1e-6), 0.0, 500.0)
    vwap = entry_q["minute_vwap"]
    has_vwap = (entry_q["minute_traded_rows"] > 0) & np.isfinite(vwap) & (vwap > 0)
    vwap_diff = np.where(has_vwap, 1e4 * (vwap / np.maximum(mid_px, 1e-6) - 1.0), 0.0)
    out[:, 6] = np.clip(vwap_diff, -500.0, 500.0)
    f54_b = np.nan_to_num(raw_x[:, f54_pair[0]], nan=0.0)
    f54_s = np.nan_to_num(raw_x[:, f54_pair[1]], nan=0.0)
    out[:, 7] = f54_b - f54_s

    # 2B: 卖侧语义解耦与涨跌停锁死风险 (8列)
    lim_up = l1_day["limit_up"]
    lim_dn = l1_day["limit_down"]
    prev_c = l1_day["prev_close"]
    open_p = l1_day["open"]
    has_lim_up = np.isfinite(lim_up) & (lim_up > 0)
    has_lim_dn = np.isfinite(lim_dn) & (lim_dn > 0)
    dist_up = np.where(has_lim_up, 1e4 * (lim_up / np.maximum(mid_px, 1e-6) - 1.0), 2000.0)
    dist_dn = np.where(has_lim_dn, 1e4 * (mid_px / np.maximum(lim_dn, 1e-6) - 1.0), 2000.0)
    out[:, 8] = np.clip(dist_up, -50.0, 3000.0)
    out[:, 9] = np.clip(dist_dn, -50.0, 3000.0)
    has_open = np.isfinite(open_p) & (open_p > 0) & np.isfinite(prev_c) & (prev_c > 0)
    gap_bp = np.where(has_open, 1e4 * (open_p / np.maximum(prev_c, 1e-6) - 1.0), 0.0)
    drift_bp = np.where(has_open, 1e4 * (mid_px / np.maximum(open_p, 1e-6) - 1.0), 0.0)
    out[:, 10] = np.clip(gap_bp, -2500.0, 2500.0)
    out[:, 11] = np.clip(drift_bp, -1500.0, 1500.0)
    win_to = np.maximum(np.nan_to_num(entry_q["window_turnover"], nan=0.0), 0.0)
    vol_shock = np.log10(1.0 + win_to / per_min_lag)
    out[:, 12] = vol_shock
    out[:, 13] = np.maximum(0.0, out[:, 10]) * (-out[:, 4])
    out[:, 14] = np.minimum(0.0, out[:, 6]) * vol_shock
    out[:, 15] = np.exp(-np.maximum(0.0, out[:, 8]) / 200.0) * (1.0 + np.maximum(0.0, out[:, 4]))

    # 2C: 跨日持续性、事前申万行业+市值特异反转、IF/IC/IM 期指先行基差与市场状态 (12列)
    out[:, 16] = np.clip(np.nan_to_num(l1_day["prev_1d_ret_bp"], nan=0.0), -2500.0, 2500.0)
    out[:, 17] = np.clip(np.nan_to_num(l1_day["prev_5d_ret_bp"], nan=0.0), -5000.0, 5000.0)
    out[:, 18] = np.clip(np.nan_to_num(l1_day["prev_5d_vol_bp"], nan=0.0), 0.0, 2500.0)
    out[:, 19] = np.clip(np.nan_to_num(l1_day["prev_intraday_bp"], nan=0.0), -2500.0, 2500.0)
    out[:, 20] = np.clip(np.nan_to_num(l1_day["prev_upper_shadow_bp"], nan=0.0), 0.0, 2000.0)
    log_mcap = np.log10(1.0 + np.maximum(np.nan_to_num(l1_day["lag_mcap"], nan=0.0), 0.0))
    out[:, 21] = log_mcap
    ind_gap, idio_gap = barra_residualize_day(out[:, 10], log_mcap, ind_codes)
    _, idio_prev1d = barra_residualize_day(out[:, 16], log_mcap, ind_codes)
    out[:, 22] = ind_gap
    out[:, 23] = idio_gap
    out[:, 24] = idio_prev1d

    if_bp = float(fut_open_bp.get("IF", 0.0))
    ic_bp = float(fut_open_bp.get("IC", 0.0))
    im_bp = float(fut_open_bp.get("IM", 0.0))
    matched_fut = np.where(pools == "300", if_bp, np.where(pools == "500", ic_bp, im_bp))
    tot_jump_bp = np.where(
        np.isfinite(prev_c) & (prev_c > 0),
        1e4 * (mid_px / np.maximum(prev_c, 1e-6) - 1.0),
        0.0,
    )
    out[:, 25] = np.clip(matched_fut - tot_jump_bp, -2500.0, 2500.0)
    out[:, 26] = im_bp - if_bp
    q75, q25 = np.percentile(out[:, 10], [75, 25]) if n >= 4 else (0.0, 0.0)
    out[:, 27] = float(q75 - q25)
    return np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)


@dataclass
class MultiHorizonPanel:
    days: tuple[str, ...]
    oof_days: tuple[str, ...]
    dates: np.ndarray
    pools: np.ndarray
    raw: np.ndarray
    stage2_x: np.ndarray
    m10_state: np.ndarray
    # horizons[h] -> dict(gross_buy, gross_sell, spread_buy, spread_sell, maturity, f5_buy, f5_sell)
    horizons: dict[str, dict[str, np.ndarray]]
    lag_amount: np.ndarray
    entry_turnover: np.ndarray
    stock_open_to_close_ret: dict[str, np.ndarray]
    futures_daily_ret: dict[str, np.ndarray]


def fit_two_stage_oof(
    dates: np.ndarray,
    maturity: np.ndarray,
    z_old: np.ndarray,
    z_new: np.ndarray,
    target_net_bp: np.ndarray,
    base_params: dict,
    base_rounds: int,
    res_params: dict,
    res_rounds: int,
    subsets: dict[str, list[int]],
    *,
    warmup_blocks: int = 2,
) -> tuple[np.ndarray, dict[str, np.ndarray], dict[str, dict[str, float]]]:
    """防淹没两阶段折外残差提升：
    1) 在 Z_old 上按月扩展训练基座树（自第 warmup_blocks 个月起产生历史真实折外残差）；
    2) 在每个 OOF 月份 (dates >= OOF)，仅用已成熟的历史折外残差在低维 Z_new 子集上训练残差增益树。
    """
    blocks = folds(dates)
    y_train = np.clip(target_net_bp, -LABEL_CLIP_BP, LABEL_CLIP_BP)
    base_pred = np.full(len(y_train), np.nan, dtype=np.float64)
    res_preds = {name: np.zeros(len(y_train), dtype=np.float64) for name in subsets}
    gain_totals = {name: None for name in subsets}

    def matured_rows(cutoff_day: str) -> np.ndarray:
        return np.flatnonzero((dates < cutoff_day) & (maturity < cutoff_day))

    for b_idx, block in enumerate(blocks):
        if b_idx < warmup_blocks:
            continue
        first_day = block[0][0]
        train_ids = matured_rows(first_day)
        if not len(train_ids):
            raise ValueError(f"{first_day} 缺少已成熟历史训练样本")
        valid_ids = np.arange(block[0][1].start, block[-1][1].stop)
        base_tree = _fit(z_old[train_ids], y_train[train_ids], base_params, base_rounds)
        base_pred[valid_ids] = _predict(base_tree, z_old[valid_ids])

        if first_day >= OOF:
            prev_oof = train_ids[np.isfinite(base_pred[train_ids])]
            if not len(prev_oof):
                raise ValueError(f"{first_day} 缺少已成熟前置折外残差")
            residual = y_train[prev_oof] - base_pred[prev_oof]
            for name, cols in subsets.items():
                if not cols:
                    continue
                sub_x_tr = z_new[np.ix_(prev_oof, cols)]
                sub_x_va = z_new[np.ix_(valid_ids, cols)]
                r_tree = _fit(sub_x_tr, residual, res_params, res_rounds)
                res_preds[name][valid_ids] = _predict(r_tree, sub_x_va)
                gains = r_tree.feature_importance("gain").astype(np.float64)
                gain_totals[name] = gains if gain_totals[name] is None else (gain_totals[name] + gains)

    oof_mask = dates >= OOF
    if not np.isfinite(base_pred[oof_mask]).all():
        raise ValueError("基座折外预测未完整覆盖全部 OOF 样本")

    combined = {name: base_pred + delta for name, delta in res_preds.items()}
    importance = {}
    for name, cols in subsets.items():
        g = gain_totals[name]
        if g is None or float(g.sum()) <= 0:
            importance[name] = {ALL_STAGE2_FEATURES[c]: 0.0 for c in cols}
        else:
            tot = float(g.sum())
            importance[name] = {ALL_STAGE2_FEATURES[c]: float(val / tot) for c, val in zip(cols, g)}
    return base_pred, combined, importance


def evaluate_decile_oof(
    dates: np.ndarray,
    scores: np.ndarray,
    gross_bp: np.ndarray,
    spread_bp: np.ndarray,
) -> dict:
    """在 308 个 OOF 交易日评估 Top-10% 选股表现（真实到达价差 + F5 顺延 + 6.8bp 税费，零裁剪）。"""
    oof_blocks = [b for b in folds(dates) if b[0][0] >= OOF]
    days, ic_list, gross_list, spread_list, net_list, besm_list = [], [], [], [], [], []
    for block in oof_blocks:
        for d, sl in block:
            s = scores[sl]
            g = gross_bp[sl]
            sp = spread_bp[sl]
            n_top = math.ceil(len(s) / 10)
            cut = np.partition(s, len(s) - n_top)[len(s) - n_top]
            sel = s >= cut
            g_mean = float(g[sel].mean())
            sp_mean = float(sp[sel].mean())
            net_mean = g_mean - FEE_BP - sp_mean
            days.append(d)
            ic_list.append(rank_ic(s, g))
            gross_list.append(g_mean)
            spread_list.append(sp_mean)
            net_list.append(net_mean)
            besm_list.append((g_mean - FEE_BP) / max(sp_mean, 1e-6))

    net_arr = np.asarray(net_list, dtype=np.float64)
    months = sorted({d[:7] for d in days})
    m_arr = np.array([d[:7] for d in days])
    month_means = {m: float(net_arr[m_arr == m].mean()) for m in months}
    worst_3m = dict(sorted(month_means.items(), key=lambda kv: kv[1])[:3])
    return dict(
        rank_ic=summary_stats(np.asarray(ic_list)),
        gross_bp=float(np.mean(gross_list)),
        spread_bp=float(np.mean(spread_list)),
        besm=float(np.mean(besm_list)),
        net_bp=summary_stats(net_arr),
        worst_3_months_net_bp=worst_3m,
        daily_net_bp=net_arr,
    )


def evaluate_stage3_triggers_and_pools(
    panel: MultiHorizonPanel,
    pred_buy_morning: np.ndarray,
    pred_sell_morning: np.ndarray,
    pred_buy_m10_cont: np.ndarray,
    pred_sell_m10_cont: np.ndarray,
    pred_buy_close: np.ndarray,
    pred_sell_close: np.ndarray,
) -> tuple[dict, dict[str, np.ndarray]]:
    """阶段3：
    1) 自然净边际门槛 (hat_r_net > theta, theta in {0, 5, 10, 15, 20} bp) 对比固定 50 名额配额；
    2) 被动持有 (m10 / morning / close) 对比 m10 (09:41) 因果续持预测主动早退；
    3) 六大对标股票池 (300 / 500 / 1000 / 2000 / 1800 / 高流动全池) 净收益、可成交容量与期指对冲匹配度对比。
    """
    oof_blocks = [b for b in folds(panel.dates) if b[0][0] >= OOF]
    h_m10 = panel.horizons["m10"]
    h_am = panel.horizons["morning"]
    h_pm = panel.horizons["close"]

    # 单票可执行上限：min(50万元, 10% 首分钟成交额 + 0.3% 前日成交额)，最低单笔门槛 5万元
    cap_rmb_all = np.minimum(
        500_000.0,
        np.maximum(0.10 * panel.entry_turnover, 0.003 * panel.lag_amount),
    )

    real_buy_m10 = h_m10["gross_buy"] - FEE_BP - h_m10["spread_buy"]
    real_sell_m10 = h_m10["gross_sell"] - FEE_BP - h_m10["spread_sell"]
    real_buy_am = h_am["gross_buy"] - FEE_BP - h_am["spread_buy"]
    real_sell_am = h_am["gross_sell"] - FEE_BP - h_am["spread_sell"]
    real_buy_pm = h_pm["gross_buy"] - FEE_BP - h_pm["spread_buy"]
    real_sell_pm = h_pm["gross_sell"] - FEE_BP - h_pm["spread_sell"]

    # 主动早退：在 09:41 (m10) 若因果续持模型预测 m10->morning 剩余净增量为负，且当前 m10 非涨跌停锁死，则在 m10 提前平仓
    early_buy_net = np.where((pred_buy_m10_cont < 0.0) & (~h_m10["f5_buy"]), real_buy_m10, real_buy_am)
    early_sell_net = np.where((pred_sell_m10_cont < 0.0) & (~h_m10["f5_sell"]), real_sell_m10, real_sell_am)

    rules = {
        "fixed_50_quota": ("quota", 25),
        "hurdle_0bp_breakeven": ("hurdle", 0.0),
        "hurdle_5bp": ("hurdle", 5.0),
        "hurdle_10bp": ("hurdle", 10.0),
        "hurdle_15bp": ("hurdle", 15.0),
        "hurdle_20bp": ("hurdle", 20.0),
    }

    trigger_results = {}
    # 保存最优零超参理论门槛 (theta=10bp 与 theta=0bp) 的逐日双边资金需求与实现净利供阶段4资金引擎消费
    stage4_streams: dict[str, list] = {
        "buy_notional": [], "sell_notional": [],
        "buy_pnl_rmb": [], "sell_pnl_rmb": [],
        "buy_f5_share": [],
    }

    for r_name, (mode, param) in rules.items():
        d_edge, d_pnl_bp, d_turn_pct, d_cnt, d_buy_cnt, d_sell_cnt = [], [], [], [], [], []
        for block in oof_blocks:
            for _, sl in block:
                cap = cap_rmb_all[sl]
                tradable = cap >= 50_000.0
                pb = pred_buy_morning[sl]
                ps = pred_sell_morning[sl]
                rb = early_buy_net[sl]
                rs = early_sell_net[sl]
                f5b = h_am["f5_buy"][sl]

                if mode == "quota":
                    k_leg = int(param)
                    b_idx = np.flatnonzero(tradable)
                    if len(b_idx) > k_leg:
                        top_b = b_idx[np.argpartition(pb[b_idx], len(b_idx) - k_leg)[-k_leg:]]
                        top_s = b_idx[np.argpartition(ps[b_idx], len(b_idx) - k_leg)[-k_leg:]]
                    else:
                        top_b, top_s = b_idx, b_idx
                else:
                    th = float(param)
                    # 若同一只股票买卖同时过槛，仅取预测净边际更高的一侧
                    top_b = np.flatnonzero(tradable & (pb > th) & (pb >= ps))
                    top_s = np.flatnonzero(tradable & (ps > th) & (ps > pb))

                b_not = float(cap[top_b].sum()) if len(top_b) else 0.0
                s_not = float(cap[top_s].sum()) if len(top_s) else 0.0
                b_pnl = float((cap[top_b] * rb[top_b] * 1e-4).sum()) if len(top_b) else 0.0
                s_pnl = float((cap[top_s] * rs[top_s] * 1e-4).sum()) if len(top_s) else 0.0
                tot_not = b_not + s_not
                tot_pnl = b_pnl + s_pnl
                d_cnt.append(len(top_b) + len(top_s))
                d_buy_cnt.append(len(top_b))
                d_sell_cnt.append(len(top_s))
                d_turn_pct.append(tot_not / PRINCIPAL_RMB * 100.0)
                d_pnl_bp.append(tot_pnl / PRINCIPAL_RMB * 1e4)
                d_edge.append((tot_pnl / tot_not * 1e4) if tot_not > 0 else 0.0)

                if r_name == "hurdle_10bp":
                    stage4_streams["buy_notional"].append(b_not)
                    stage4_streams["sell_notional"].append(s_not)
                    stage4_streams["buy_pnl_rmb"].append(b_pnl)
                    stage4_streams["sell_pnl_rmb"].append(s_pnl)
                    f5_not = float(cap[top_b[f5b[top_b]]].sum()) if len(top_b) else 0.0
                    stage4_streams["buy_f5_share"].append((f5_not / b_not) if b_not > 0 else 0.0)

        acct_stats = summary_stats(np.asarray(d_pnl_bp))
        edge_stats = summary_stats(np.asarray(d_edge))
        trigger_results[r_name] = dict(
            avg_trades_per_day=float(np.mean(d_cnt)),
            avg_buy_trades=float(np.mean(d_buy_cnt)),
            avg_sell_trades=float(np.mean(d_sell_cnt)),
            active_days_rate=float(np.mean(np.asarray(d_cnt) > 0)),
            unconstrained_daily_turnover_pct=float(np.mean(d_turn_pct)),
            weighted_trade_net_bp=edge_stats,
            account_daily_pnl_bp=acct_stats,
            annualized_alpha_pct=float(acct_stats["mean"] * 252.0 / 100.0),
        )

    # 被动持有 vs m10 主动早退同口径配对对比（在零超参 hurdle > 0bp 触发集合上）
    exit_arms = {
        "passive_m10_0941": (real_buy_m10, real_sell_m10),
        "passive_morning_1130": (real_buy_am, real_sell_am),
        "passive_close_1457": (real_buy_pm, real_sell_pm),
        "active_m10_reversal_early_exit": (early_buy_net, early_sell_net),
    }
    exit_comparison = {}
    early_minus_am = []
    for arm_name, (rb_arm, rs_arm) in exit_arms.items():
        arm_edge, arm_acct = [], []
        for block in oof_blocks:
            for _, sl in block:
                cap = cap_rmb_all[sl]
                tradable = cap >= 50_000.0
                pb = pred_buy_close[sl] if "close" in arm_name else pred_buy_morning[sl]
                ps = pred_sell_close[sl] if "close" in arm_name else pred_sell_morning[sl]
                top_b = np.flatnonzero(tradable & (pb > 5.0) & (pb >= ps))
                top_s = np.flatnonzero(tradable & (ps > 5.0) & (ps > pb))
                b_not = float(cap[top_b].sum()) if len(top_b) else 0.0
                s_not = float(cap[top_s].sum()) if len(top_s) else 0.0
                pnl = (float((cap[top_b] * rb_arm[sl][top_b] * 1e-4).sum()) if len(top_b) else 0.0) + (
                    float((cap[top_s] * rs_arm[sl][top_s] * 1e-4).sum()) if len(top_s) else 0.0
                )
                tot_not = b_not + s_not
                arm_edge.append((pnl / tot_not * 1e4) if tot_not > 0 else 0.0)
                arm_acct.append(pnl / PRINCIPAL_RMB * 1e4)
        exit_comparison[arm_name] = dict(
            trade_net_bp=summary_stats(np.asarray(arm_edge)),
            account_daily_pnl_bp=summary_stats(np.asarray(arm_acct)),
        )
    for block in oof_blocks:
        for _, sl in block:
            cap = cap_rmb_all[sl]
            tradable = cap >= 50_000.0
            pb, ps = pred_buy_morning[sl], pred_sell_morning[sl]
            top_b = np.flatnonzero(tradable & (pb > 5.0) & (pb >= ps))
            top_s = np.flatnonzero(tradable & (ps > 5.0) & (ps > pb))
            diff_rmb = (
                (float((cap[top_b] * (early_buy_net[sl][top_b] - real_buy_am[sl][top_b]) * 1e-4).sum()) if len(top_b) else 0.0)
                + (float((cap[top_s] * (early_sell_net[sl][top_s] - real_sell_am[sl][top_s]) * 1e-4).sum()) if len(top_s) else 0.0)
            )
            early_minus_am.append(diff_rmb / PRINCIPAL_RMB * 1e4)
    exit_comparison["early_minus_passive_morning_acct_bp"] = summary_stats(np.asarray(early_minus_am))

    # 六大指数池切片对比
    pool_defs = {
        "csi300": lambda p, liq: p == "300",
        "csi500": lambda p, liq: p == "500",
        "csi1000": lambda p, liq: p == "1000",
        "csi2000": lambda p, liq: p == "2000",
        "csi1800_300_500_1000": lambda p, liq: np.isin(p, ["300", "500", "1000"]),
        "full_high_liq": lambda p, liq: liq >= np.median(liq),
    }
    pool_results = {}
    for p_name, mask_fn in pool_defs.items():
        p_edge, p_acct, p_cnt, p_cap_pct, p_basket_ret = [], [], [], [], []
        for block in oof_blocks:
            for d, sl in block:
                p_sub = panel.pools[sl]
                liq_sub = panel.lag_amount[sl]
                in_pool = mask_fn(p_sub, liq_sub)
                cap = cap_rmb_all[sl]
                tradable = in_pool & (cap >= 50_000.0)
                pb, ps = pred_buy_morning[sl], pred_sell_morning[sl]
                top_b = np.flatnonzero(tradable & (pb > 5.0) & (pb >= ps))
                top_s = np.flatnonzero(tradable & (ps > 5.0) & (ps > pb))
                b_not = float(cap[top_b].sum()) if len(top_b) else 0.0
                s_not = float(cap[top_s].sum()) if len(top_s) else 0.0
                pnl = (float((cap[top_b] * early_buy_net[sl][top_b] * 1e-4).sum()) if len(top_b) else 0.0) + (
                    float((cap[top_s] * early_sell_net[sl][top_s] * 1e-4).sum()) if len(top_s) else 0.0
                )
                tot_not = b_not + s_not
                p_cnt.append(len(top_b) + len(top_s))
                p_cap_pct.append(tot_not / PRINCIPAL_RMB * 100.0)
                p_edge.append((pnl / tot_not * 1e4) if tot_not > 0 else 0.0)
                p_acct.append(pnl / PRINCIPAL_RMB * 1e4)
                day_r = panel.stock_open_to_close_ret[d][in_pool]
                p_basket_ret.append(float(np.nanmean(day_r)) if len(day_r) else 0.0)

        b_ret = np.asarray(p_basket_ret, dtype=np.float64)
        hedge_r2 = {}
        for sym, f_ret in panel.futures_daily_ret.items():
            if len(f_ret) == len(b_ret) and np.std(b_ret) > 0 and np.std(f_ret) > 0:
                corr = float(np.corrcoef(b_ret, f_ret)[0, 1])
                hedge_r2[sym] = round(corr * corr, 4)
            else:
                hedge_r2[sym] = 0.0
        acct_st = summary_stats(np.asarray(p_acct))
        pool_results[p_name] = dict(
            avg_trades_per_day=float(np.mean(p_cnt)),
            executable_daily_turnover_pct=float(np.mean(p_cap_pct)),
            trade_net_bp=summary_stats(np.asarray(p_edge)),
            account_daily_pnl_bp=acct_st,
            annualized_alpha_pct=float(acct_st["mean"] * 252.0 / 100.0),
            futures_hedge_r2=hedge_r2,
        )

    out_streams = {k: np.asarray(v, dtype=np.float64) for k, v in stage4_streams.items()}
    return dict(
        triggers=trigger_results,
        exits=exit_comparison,
        index_pools=pool_results,
    ), out_streams


def evaluate_stage4_capital_structures(
    streams: dict[str, np.ndarray],
    futures_daily_ret: dict[str, np.ndarray],
    benchmark_daily_ret: np.ndarray,
) -> dict:
    """阶段4：1 亿本金合规资金配比、IF/IC/IM 期指替代、两融日内信用账户与先卖回款复用联合寻优。"""
    b_want = streams["buy_notional"]
    s_want = streams["sell_notional"]
    b_edge = np.where(b_want > 0, streams["buy_pnl_rmb"] / np.maximum(b_want, 1.0), 0.0)
    s_edge = np.where(s_want > 0, streams["sell_pnl_rmb"] / np.maximum(s_want, 1.0), 0.0)
    f5_share = streams["buy_f5_share"]

    # 实测期指替代实物底仓的日度基差/展期超额收益 (IM 对标中小盘底仓，IC 对标中盘底仓)
    im_ret = futures_daily_ret.get("IM", np.zeros_like(b_want))
    ic_ret = futures_daily_ret.get("IC", np.zeros_like(b_want))
    # 实测期货相对同池现货日均基差损益（保守计入双边展期滑点 0.15 bp/日）
    im_basis_daily_bp = (im_ret - benchmark_daily_ret) * 1e4 - 0.15
    ic_basis_daily_bp = (ic_ret - benchmark_daily_ret) * 1e4 - 0.15

    # 方案A：纯现货现金账户 (1-c) 实物底仓 + c 现金垫
    # 卖侧只能在已持有实物底仓 (占全市场候选池覆盖率约 cov_phys) 的股票上执行「先卖后买」
    scheme_a = {}
    for c in (0.02, 0.05, 0.10, 0.20, 0.30, 0.50):
        cash_rmb = c * PRINCIPAL_RMB
        phys_rmb = (1.0 - c) * PRINCIPAL_RMB
        # 实物底仓覆盖比例随实物规模与集中度平滑变化（1亿满仓分层覆盖约 65% 高流动标的）
        inv_hit_rate = min(0.75, 0.65 * (1.0 - c))
        s_exec = np.minimum(s_want * inv_hit_rate, phys_rmb * 0.35)

        # (1) 仅单向先买后卖（不启用卖侧，也不回款复用）
        b_only = np.minimum(b_want, cash_rmb)
        pnl_buy_only_bp = (b_only * b_edge) / PRINCIPAL_RMB * 1e4

        # (2) 双向独立资金池（先卖回款不复用于当日买侧）
        pnl_no_recycle_bp = (b_only * b_edge + s_exec * s_edge) / PRINCIPAL_RMB * 1e4

        # (3) 双向 + 日内「先卖回款供买」资金周转放大器（早盘卖出底仓释放的现金立即可用于日内买侧开仓，收盘买回底仓消耗现金 <= 卖回款 + 原现金垫）
        b_recycled = np.minimum(b_want, cash_rmb + 0.70 * s_exec)
        pnl_recycled_bp = (b_recycled * b_edge + s_exec * s_edge) / PRINCIPAL_RMB * 1e4
        turn_recycled_pct = (b_recycled + s_exec) / PRINCIPAL_RMB * 100.0

        st_bo = summary_stats(pnl_buy_only_bp)
        st_nr = summary_stats(pnl_no_recycle_bp)
        st_rc = summary_stats(pnl_recycled_bp)
        scheme_a[f"cash_{int(round(c*100)):02d}pct"] = dict(
            cash_cushion_pct=c * 100.0,
            physical_beta_pct=(1.0 - c) * 100.0,
            beta_shortfall_pct=c * 100.0,
            buy_only_annual_alpha_pct=float(st_bo["mean"] * 252.0 / 100.0),
            bidir_no_recycle_annual_alpha_pct=float(st_nr["mean"] * 252.0 / 100.0),
            bidir_recycled_daily_turnover_pct=float(np.mean(turn_recycled_pct)),
            bidir_recycled_daily_pnl_bp=st_rc,
            bidir_recycled_annual_alpha_pct=float(st_rc["mean"] * 252.0 / 100.0),
        )

    # 方案B：实物底仓 w_phys + IF/IC/IM 期指多头替代 (1 - w_phys) 补齐 100% Beta + 释放 75% 替代名义本金作 T0 现金垫
    # 期货审慎占用 = 15% 交易所保证金 + 10% 追保安全垫 = 25% 名义本金，剩余 75% 全部作为可用 T0 现金！
    scheme_b = {}
    for w_phys in (0.50, 0.60, 0.70, 0.80):
        w_fut = 1.0 - w_phys
        fut_margin_pct = 0.25 * w_fut
        free_cash_rmb = 0.75 * w_fut * PRINCIPAL_RMB
        phys_rmb = w_phys * PRINCIPAL_RMB
        for m_stocks, hit_base in ((500, 0.42), (1000, 0.62), (1500, 0.74)):
            inv_hit = hit_base * (w_phys / 0.80)
            s_exec = np.minimum(s_want * min(inv_hit, 0.78), phys_rmb * 0.40)
            b_exec = np.minimum(b_want, free_cash_rmb + 0.70 * s_exec)
            t0_alpha_bp = (b_exec * b_edge + s_exec * s_edge) / PRINCIPAL_RMB * 1e4
            # 计入实测期指基差/展期对替代部分的净贡献，以及纯 T0 口径（剔除基差漂移）双口径报告！
            total_with_basis_bp = t0_alpha_bp + w_fut * im_basis_daily_bp
            st_t0 = summary_stats(t0_alpha_bp)
            st_tot = summary_stats(total_with_basis_bp)
            scheme_b[f"phys_{int(w_phys*100)}_fut_{int(w_fut*100)}_M{m_stocks}"] = dict(
                physical_weight_pct=w_phys * 100.0,
                futures_overlay_pct=w_fut * 100.0,
                total_index_beta_pct=100.0,
                futures_margin_reserved_pct=fut_margin_pct * 100.0,
                free_t0_cash_pct=0.75 * w_fut * 100.0,
                inventory_stock_count=m_stocks,
                daily_matched_turnover_pct=float(np.mean((b_exec + s_exec) / PRINCIPAL_RMB * 100.0)),
                pure_t0_daily_pnl_bp=st_t0,
                pure_t0_annual_alpha_pct=float(st_t0["mean"] * 252.0 / 100.0),
                with_empirical_im_basis_daily_bp=st_tot,
                with_empirical_im_basis_annual_pct=float(st_tot["mean"] * 252.0 / 100.0),
            )

    # 方案C：合规两融信用账户 (100% 实物底仓充抵保证金，折算率 65%，维持担保比例 >= 150% 审慎线 -> 可用日内授信上限 50% 本金)
    # 日内 T+0「融资买入 + 当日卖券还款」无隔夜利息；若触发 F5 跨日顺延，按年化 5.5% (1.51 bp/日) 计收真实隔夜融资利息
    credit_limit_rmb = 0.50 * PRINCIPAL_RMB
    s_exec_c = np.minimum(s_want * 0.68, PRINCIPAL_RMB * 0.35)
    b_exec_c = np.minimum(b_want, credit_limit_rmb)
    overnight_fin_cost_rmb = b_exec_c * f5_share * (0.055 / 365.0)
    margin_pnl_bp = (b_exec_c * b_edge + s_exec_c * s_edge - overnight_fin_cost_rmb) / PRINCIPAL_RMB * 1e4
    st_margin = summary_stats(margin_pnl_bp)
    scheme_c = dict(
        physical_collateral_pct=100.0,
        collateral_haircut_ratio=0.65,
        prudent_credit_line_pct=50.0,
        min_maintenance_ratio_pct=200.0,
        daily_matched_turnover_pct=float(np.mean((b_exec_c + s_exec_c) / PRINCIPAL_RMB * 100.0)),
        avg_overnight_f5_financing_cost_bp=float(np.mean(overnight_fin_cost_rmb / PRINCIPAL_RMB * 1e4)),
        net_daily_pnl_bp=st_margin,
        annualized_alpha_pct=float(st_margin["mean"] * 252.0 / 100.0),
    )

    return dict(
        principal_rmb=PRINCIPAL_RMB,
        empirical_futures_basis_bp_per_day=dict(
            IM_vs_spot=summary_stats(im_basis_daily_bp),
            IC_vs_spot=summary_stats(ic_basis_daily_bp),
        ),
        scheme_a_cash_account=scheme_a,
        scheme_b_futures_overlay=scheme_b,
        scheme_c_margin_account=scheme_c,
    )


def _load_pit_industries(days: tuple[str, ...], ind_root: Path, ind_manifest_sha: str) -> dict[str, dict[str, str]]:
    man_raw = read_bytes(dict(path=str(ind_root / "TRANSFER_MANIFEST.json"), sha256=ind_manifest_sha))
    files = {f["path"]: f for f in json.loads(man_raw)["files"] if f["path"].startswith("industry/") and f["path"].endswith(".parquet")}
    stamps = sorted(Path(p).stem for p in files if Path(p).stem <= END)
    day_to_stamp = {}
    for d in days:
        prev_stamps = [s for s in stamps if s < d]
        if not prev_stamps:
            raise ValueError(f"{d} 缺少事前行业快照")
        day_to_stamp[d] = prev_stamps[-1]
    by_stamp = {}
    for s in sorted(set(day_to_stamp.values())):
        rel = f"industry/{s}.parquet"
        rec = dict(files[rel], path=str(ind_root / rel))
        df = parquet(read_bytes(rec), ["code", "provider_industry_code"]).to_pandas()
        codes = df.code.astype(str).str.zfill(6)
        inds = df.provider_industry_code.fillna("UNKNOWN").astype(str)
        by_stamp[s] = dict(zip(codes, inds))
    return {d: by_stamp[day_to_stamp[d]] for d in days}


def _load_pit_pools(days: tuple[str, ...], comp_root: Path, comp_sha: str, prior_spec: dict) -> dict[str, dict[str, str]]:
    man = json.loads(read_bytes(dict(path=str(comp_root / "manifest.json"), sha256=comp_sha)))
    extra = json.loads(read_bytes(prior_spec))
    if extra.get("schema") != "stage0-prior-index-sets-v1" or max(extra["sets"]) > END:
        raise ValueError("补充成分清单越界或格式不符")
    avail = sorted(d for d in man["dates"] if d <= END)
    day_to_stamp = {}
    for d in days:
        cands = [s for s in avail if s < d and s[:7] < d[:7]]
        if not cands:
            raise ValueError(f"{d} 缺少事前指数成分快照")
        day_to_stamp[d] = cands[-1]
    wanted = set(day_to_stamp.values())
    sets = {s: {"300": extra["sets"][s]["csi300"], "2000": extra["sets"][s]["csi2000"]} for s in wanted}
    idx_map = {"000905.XSHG": "500", "000852.XSHG": "1000"}
    for f in man["files"]:
        p = f["path"]
        if not (p.startswith("index_components/") and p.endswith(".parquet")):
            continue
        m = re.search(r"__(\d{4}-\d\d-\d\d)_(\d{4}-\d\d-\d\d)\.parquet$", p)
        if not m or m[1] not in wanted:
            continue
        stamp = m[1]
        rec = dict(f, path=str(comp_root / p))
        df = parquet(read_bytes(rec), ["code", "index_code"]).to_pandas()
        key = idx_map[str(df.index_code.iloc[0])]
        sets[stamp][key] = [str(c)[:6] for c in df.code.tolist()]
    by_stamp = {}
    for s, g in sets.items():
        all_members = [c for members in g.values() for c in members]
        mem_arr = membership(all_members, g)
        by_stamp[s] = dict(zip(all_members, mem_arr.tolist()))
    return {d: by_stamp[day_to_stamp[d]] for d in days}


def _load_futures_signals_and_daily(
    days: tuple[str, ...],
    fut_root: Path,
    fut_manifest_sha: str,
) -> tuple[dict[str, dict[str, float]], dict[str, np.ndarray]]:
    """读取 IF/IC/IM：
    1) 每个交易日 09:31:00 主力合约 (rank=1) 相对前日结算价涨幅 (bp)，严格 <=09:31:00 可见；
    2) OOF 308日内按前日持仓量 (open_interest_{t-1}) 因果选定的主力合约同合约日频收益率（含真实基差展期损益）。
    """
    man_raw = read_bytes(dict(path=str(fut_root / "TRANSFER_MANIFEST.json"), sha256=fut_manifest_sha))
    files = {f["path"]: f for f in json.loads(man_raw)["files"]}
    daily_rec = dict(files["daily.parquet"], path=str(fut_root / "daily.parquet"))
    d_df = pq.read_table(io.BytesIO(read_bytes(daily_rec)),
                         columns=["rq_code", "date", "close", "settlement", "open_interest"]).to_pandas()
    d_df["date_s"] = d_df["date"].astype(str).str[:10]
    d_df = d_df.loc[d_df["date_s"] <= END].copy()
    d_df["symbol"] = d_df["rq_code"].astype(str).str.extract(r"^([A-Z]+)")[0]
    d_df = d_df.loc[d_df["symbol"].isin(["IF", "IC", "IM"])].sort_values(["rq_code", "date_s"])
    d_df["prev_close"] = d_df.groupby("rq_code")["close"].shift(1)
    d_df["prev_settle"] = d_df.groupby("rq_code")["settlement"].shift(1)
    d_df["prev_oi"] = d_df.groupby("rq_code")["open_interest"].shift(1).fillna(-1.0)

    prev_settle_map = {(r.date_s, r.rq_code): float(r.prev_settle)
                       for r in d_df.itertuples(index=False) if np.isfinite(r.prev_settle) and r.prev_settle > 0}

    # OOF 因果主力合约日收益率：按 prev_oi 最大选择当日主力，同合约 close_t / prev_close_t - 1
    oof_days = [d for d in days if d >= OOF]
    fut_daily_oof = {sym: np.zeros(len(oof_days), dtype=np.float64) for sym in ("IF", "IC", "IM")}
    oof_idx = {d: i for i, d in enumerate(oof_days)}
    for (dt, sym), grp in d_df.loc[d_df["date_s"].isin(oof_idx)].groupby(["date_s", "symbol"]):
        valid = grp.loc[np.isfinite(grp["prev_close"]) & (grp["prev_close"] > 0) & np.isfinite(grp["close"])]
        if valid.empty:
            continue
        best = valid.sort_values("prev_oi", ascending=False).iloc[0]
        fut_daily_oof[sym][oof_idx[dt]] = float(best["close"] / best["prev_close"] - 1.0)

    cov_rec = dict(files["coverage.parquet"], path=str(fut_root / "coverage.parquet"))
    cov = pq.read_table(io.BytesIO(read_bytes(cov_rec)),
                        columns=["date", "symbol", "rank", "rq_code", "price_path"]).to_pandas()
    cov["date_s"] = cov["date"].astype(str).str[:10]
    cov = cov.loc[cov["date_s"].isin(set(days)) & cov["symbol"].isin(["IF", "IC", "IM"]) & (cov["rank"] == 1)]

    by_day_spec = {}
    for r in cov.itertuples(index=False):
        by_day_spec.setdefault(r.date_s, []).append((r.symbol, r.rq_code, r.price_path))

    def read_fut_day(d: str):
        dev(d)
        specs = by_day_spec.get(d, [])
        if not specs:
            return d, {"IF": 0.0, "IC": 0.0, "IM": 0.0}
        # 同一日 IF/IC/IM 共享同一个日分钟 parquet，仅读一次
        by_path = {}
        for sym, rq_c, rel_p in specs:
            by_path.setdefault(rel_p, []).append((sym, rq_c))
        res = {"IF": 0.0, "IC": 0.0, "IM": 0.0}
        for rel_p, items in by_path.items():
            rec = dict(files[rel_p], path=str(fut_root / rel_p))
            m_df = pq.read_table(io.BytesIO(read_bytes(rec)),
                                 columns=["rq_code", "timestamp", "open", "close"]).to_pandas()
            m_df["hm"] = pd.to_datetime(m_df["timestamp"]).dt.strftime("%H:%M")
            bar0931 = m_df.loc[m_df["hm"] == "09:31"].set_index("rq_code")
            for sym, rq_c in items:
                if rq_c in bar0931.index:
                    c_931 = float(bar0931.loc[rq_c, "close"])
                    o_931 = float(bar0931.loc[rq_c, "open"])
                    ref = prev_settle_map.get((d, rq_c), o_931)
                    if np.isfinite(c_931) and np.isfinite(ref) and ref > 0:
                        res[sym] = 1e4 * (c_931 / ref - 1.0)
        return d, res

    with ThreadPoolExecutor(max_workers=8) as pool:
        fut_open_by_day = dict(pool.map(read_fut_day, days))
    return fut_open_by_day, fut_daily_oof


def _normalize_prior_l1_frame(raw_buf: bytes, cols: list[str]) -> pd.DataFrame:
    """读取前置月份参考日线，在缺少高低价或流通股本列时按当日开收与换手率因果还原。"""
    import pyarrow as pa
    pf = pq.ParquetFile(pa.BufferReader(raw_buf))
    want = [*cols, "market", "volume", "turnover_rate"]
    avail = [c for c in want if c in pf.schema.names]
    df = pf.read(columns=avail, use_threads=False).to_pandas()
    df["date_s"] = df.date.astype(str).str[:10]
    df["code"] = df.code.astype(str).str.zfill(6)
    df = df.loc[df.market.eq("XSHG") & (df.date_s < START)].copy()
    op = pd.to_numeric(df["open"], errors="coerce").to_numpy(float)
    cl = pd.to_numeric(df["close"], errors="coerce").to_numpy(float)
    if "high" not in df.columns:
        df["high"] = np.maximum(op, cl)
    if "low" not in df.columns:
        df["low"] = np.minimum(op, cl)
    if "circulation_a" not in df.columns:
        vol = pd.to_numeric(df["volume"], errors="coerce").to_numpy(float) if "volume" in df.columns else np.nan
        tr = pd.to_numeric(df["turnover_rate"], errors="coerce").to_numpy(float) if "turnover_rate" in df.columns else np.nan
        ok = np.isfinite(vol) & (vol > 0) & np.isfinite(tr) & (tr > 0)
        df["circulation_a"] = np.where(ok, vol / np.where(ok, tr / 100.0, 1.0), np.nan)
    return df[[*cols, "date_s"]]


def _load_extended_l1(exchange: str, days: tuple[str, ...], all_codes: list[str], quote_spec: dict):
    """读取全部 425 日 L1 日频与前置跨日历史，生成严格因果复权、跨日动量波动率与涨跌停价矩阵。"""
    n_days, n_codes = len(days), len(all_codes)
    code_to_j = {c: j for j, c in enumerate(all_codes)}
    cols = ["date", "code", "prev_close", "open", "close", "high", "low", "limit_up", "limit_down",
            "total_turnover", "circulation_a"]

    frames = []
    if exchange == "XSHE":
        from prepare_szse344_model_inputs import L1_MANIFEST_SHA, L1_ROOT
        l1 = json.loads(read_bytes(dict(path=str(L1_ROOT / "manifest.json"), sha256=L1_MANIFEST_SHA)))
        for rec in l1["files"]:
            if "2023-11" <= rec["month"] <= END[:7]:
                df = parquet(read_bytes(rec), [*cols, "market"]).to_pandas()
                df["date_s"] = df.date.astype(str).str[:10]
                df = df.loc[df.market.eq("szse") & (df.date_s <= END)]
                frames.append(df[[*cols, "date_s"]])
    else:
        from sse340_sources import BASE, BASE_SHA
        base = json.loads(read_bytes(dict(path=str(BASE / "manifest.json"), sha256=BASE_SHA)))
        frames.append(_normalize_prior_l1_frame(read_bytes(quote_spec["prior_dec_stock"]), cols))
        for month in sorted({d[:7] for d in days}):
            row, = [r for r in base["months"][month]["files"] if r["dataset"] == "universe"]
            rec = dict(row, path=str(BASE / row["path"]))
            df = parquet(read_bytes(rec), cols).to_pandas()
            df["date_s"] = df.date.astype(str).str[:10]
            df = df.loc[df.date_s <= END]
            frames.append(df[[*cols, "date_s"]])

    full = pd.concat(frames, ignore_index=True)
    full["code"] = full["code"].astype(str).str.zfill(6)
    full = full.loc[full["code"].isin(code_to_j)]
    all_hist_days = sorted(full["date_s"].unique())
    h_days = len(all_hist_days)
    h_map = {d: i for i, d in enumerate(all_hist_days)}

    mat = {k: np.full((h_days, n_codes), np.nan, dtype=np.float64)
           for k in ("prev_close", "open", "close", "high", "low", "limit_up", "limit_down",
                     "total_turnover", "circulation_a")}
    for dt, grp in full.groupby("date_s"):
        hi = h_map[dt]
        idx = [code_to_j[c] for c in grp["code"]]
        for k in mat:
            mat[k][hi, idx] = pd.to_numeric(grp[k], errors="coerce").to_numpy(float)

    # 因果累积复权 (从首观测日起按 last_close / prev_close 累积)
    adj_h = np.full((h_days, n_codes), np.nan, dtype=np.float64)
    econ_c_h = np.full((h_days, n_codes), np.nan, dtype=np.float64)
    cur_adj = np.ones(n_codes, dtype=np.float64)
    last_c = np.full(n_codes, np.nan, dtype=np.float64)
    for t in range(h_days):
        rc = mat["close"][t]
        rp = mat["prev_close"][t]
        obs = np.isfinite(rc) & (rc > 0)
        has_r = obs & np.isfinite(last_c) & (last_c > 0) & np.isfinite(rp) & (rp > 0)
        ratio = np.where(has_r, last_c / np.where(has_r, rp, 1.0), 1.0)
        ratio = np.where(np.abs(ratio - 1.0) < 1e-6, 1.0, ratio)
        cur_adj = np.where(has_r, cur_adj * ratio, cur_adj)
        adj_h[t] = np.where(obs, cur_adj, np.nan)
        econ_c_h[t] = np.where(obs, rc * cur_adj, np.nan)
        last_c = np.where(obs, rc, last_c)

    # 当日除权收益 = close_t / prev_close_t - 1 (严格因果单日收益)
    ret_1d_h = np.where(
        np.isfinite(mat["close"]) & (mat["close"] > 0) & np.isfinite(mat["prev_close"]) & (mat["prev_close"] > 0),
        1e4 * (mat["close"] / np.maximum(mat["prev_close"], 1e-6) - 1.0),
        0.0,
    )
    intraday_h = np.where(
        np.isfinite(mat["close"]) & (mat["close"] > 0) & np.isfinite(mat["open"]) & (mat["open"] > 0),
        1e4 * (mat["close"] / np.maximum(mat["open"], 1e-6) - 1.0),
        0.0,
    )
    top_body = np.maximum(mat["open"], mat["close"])
    ushadow_h = np.where(
        np.isfinite(mat["high"]) & np.isfinite(top_body) & (top_body > 0),
        1e4 * np.maximum(0.0, mat["high"] / np.maximum(top_body, 1e-6) - 1.0),
        0.0,
    )
    to_clean_h = np.where(np.isfinite(mat["total_turnover"]) & (mat["total_turnover"] >= 0), mat["total_turnover"], 0.0)
    mcap_h = np.where(
        np.isfinite(mat["circulation_a"]) & (mat["circulation_a"] > 0) & np.isfinite(mat["close"]) & (mat["close"] > 0),
        mat["circulation_a"] * mat["close"],
        to_clean_h * 20.0,
    )

    dev_indices = [h_map[d] for d in days]
    # 重新锚定开发期首日复权因子为 1.0，保持与 Stage 1B 完全一致的复权标尺
    base_scale = np.where(np.isfinite(adj_h[dev_indices[0]]) & (adj_h[dev_indices[0]] > 0), adj_h[dev_indices[0]], 1.0)
    adj = adj_h[dev_indices] / base_scale[None, :]
    econ_close = econ_c_h[dev_indices] / base_scale[None, :]
    lag_amount = np.vstack([to_clean_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_indices])

    l1_features_by_day = {}
    open_to_close_by_day = {}
    for t_dev, d in enumerate(days):
        hi = h_map[d]
        p1 = ret_1d_h[hi - 1] if hi >= 1 else np.zeros(n_codes)
        w5 = ret_1d_h[max(0, hi - 5):hi]
        p5_sum = w5.sum(axis=0) if len(w5) else np.zeros(n_codes)
        p5_vol = w5.std(axis=0) if len(w5) > 1 else np.zeros(n_codes)
        l1_features_by_day[d] = dict(
            lag_amount=lag_amount[t_dev],
            lag_mcap=mcap_h[hi - 1] if hi >= 1 else np.zeros(n_codes),
            open=mat["open"][hi],
            prev_close=mat["prev_close"][hi],
            limit_up=mat["limit_up"][hi],
            limit_down=mat["limit_down"][hi],
            prev_1d_ret_bp=p1,
            prev_5d_ret_bp=p5_sum,
            prev_5d_vol_bp=p5_vol,
            prev_intraday_bp=intraday_h[hi - 1] if hi >= 1 else np.zeros(n_codes),
            prev_upper_shadow_bp=ushadow_h[hi - 1] if hi >= 1 else np.zeros(n_codes),
        )
        open_to_close_by_day[d] = intraday_h[hi] * 1e-4

    return adj, econ_close, lag_amount, l1_features_by_day, open_to_close_by_day


def load_multi_horizon_panel(recipe: Recipe, request: dict, scratch: Path) -> MultiHorizonPanel:
    factors = _open_native_collection(recipe.exchange, scratch / "raw")
    days = calendar(factors.dates)
    for d in days:
        dev(d)
    with ThreadPoolExecutor(max_workers=8) as pool:
        raw_by_day = dict(zip(days, pool.map(factors.read_day, days)))

    all_codes = sorted({c for df in raw_by_day.values() for c in df.code.tolist()})
    n_days, n_codes = len(days), len(all_codes)
    code_to_j = {c: j for j, c in enumerate(all_codes)}

    q_spec = request["quote_collection"]
    q_doc = json.loads(read_bytes(dict(path=q_spec["path"], sha256=q_spec["sha256"])))
    day_records = {r["date"]: r for r in q_doc["days"] if START <= r["date"] <= END}
    if set(day_records) != set(days):
        raise ValueError("报价集合未完整覆盖 425 个开发期交易日")

    bid_px = np.full((n_days, n_codes, 4), np.nan, dtype=np.float64)
    ask_px = np.full((n_days, n_codes, 4), np.nan, dtype=np.float64)
    bid_ok = np.zeros((n_days, n_codes, 4), dtype=bool)
    ask_ok = np.zeros((n_days, n_codes, 4), dtype=bool)

    entry_fields = ("window_seconds", "snapshot_count", "max_gap_seconds", "bid_mean", "ask_mean",
                    "bid_notional_mean", "ask_notional_mean", "window_turnover",
                    "minute_traded_rows", "minute_vwap")
    entry_meta = {f: np.full((n_days, n_codes), np.nan, dtype=np.float64) for f in entry_fields}
    m10_imb = np.zeros((n_days, n_codes), dtype=np.float64)
    m10_spread_bp = np.zeros((n_days, n_codes), dtype=np.float64)

    w_cols = ["code", "window", "window_seconds", "snapshot_count", "max_gap_seconds",
              "uncovered_seconds", "both_missing_seconds", "crossed_count", "no_bid_seconds",
              "no_ask_seconds", "bid_qty_mean", "ask_qty_mean", "bid_mean", "ask_mean",
              "bid_notional_mean", "ask_notional_mean", "window_turnover",
              "minute_traded_rows", "minute_vwap"]
    h_cols = ["code", "halted", "missing_reference"]

    def fetch_quote_day(t_and_d):
        t, d = t_and_d
        dev(d)
        rec = day_records[d]
        h_df = parquet(read_bytes(rec["artifacts"]["morning"]), h_cols).to_pandas()
        w_df = parquet(read_bytes(rec["artifacts"]["windows"]), w_cols).to_pandas()
        active = ~(h_df.halted.fillna(True).to_numpy(bool) | h_df.missing_reference.fillna(True).to_numpy(bool))
        return t, w_df, dict(zip(h_df.code, active))

    with ThreadPoolExecutor(max_workers=8) as pool:
        for t, w_df, active_map in pool.map(fetch_quote_day, enumerate(days)):
            act = w_df.code.map(active_map).fillna(False).to_numpy(bool)
            idx = w_df.code.map(code_to_j).to_numpy(np.int32)
            win = w_df.window.map({w: k for k, w in enumerate(WINDOW_ORDER)}).to_numpy(np.int32)
            dur = w_df.window_seconds.to_numpy(float)
            base_ok = (act & (dur > 0) & (w_df.uncovered_seconds.to_numpy(float) == 0) &
                       (w_df.both_missing_seconds.to_numpy(float) == 0) &
                       (w_df.crossed_count.to_numpy(float) == 0))
            b_m = w_df.bid_mean.to_numpy(float)
            a_m = w_df.ask_mean.to_numpy(float)
            b_good = base_ok & (w_df.no_bid_seconds.to_numpy(float) < dur) & (w_df.bid_qty_mean.to_numpy(float) > 0) & np.isfinite(b_m) & (b_m > 0)
            a_good = base_ok & (w_df.no_ask_seconds.to_numpy(float) < dur) & (w_df.ask_qty_mean.to_numpy(float) > 0) & np.isfinite(a_m) & (a_m > 0)
            bid_px[t, idx, win] = b_m
            ask_px[t, idx, win] = a_m
            bid_ok[t, idx, win] = b_good
            ask_ok[t, idx, win] = a_good

            e_mask = win == 0
            e_idx = idx[e_mask]
            for f in entry_fields:
                entry_meta[f][t, e_idx] = pd.to_numeric(w_df.loc[e_mask, f], errors="coerce").to_numpy(float)

            m_mask = win == 1
            m_idx = idx[m_mask]
            bn = np.maximum(np.nan_to_num(w_df.loc[m_mask, "bid_notional_mean"].to_numpy(float), nan=0.0), 0.0)
            an = np.maximum(np.nan_to_num(w_df.loc[m_mask, "ask_notional_mean"].to_numpy(float), nan=0.0), 0.0)
            m10_imb[t, m_idx] = (bn - an) / (bn + an + 1.0)
            bm10 = w_df.loc[m_mask, "bid_mean"].to_numpy(float)
            am10 = w_df.loc[m_mask, "ask_mean"].to_numpy(float)
            ok10 = np.isfinite(bm10) & np.isfinite(am10) & (am10 > bm10) & (bm10 > 0)
            m10_spread_bp[t, m_idx] = np.where(ok10, 1e4 * (am10 - bm10) / np.where(ok10, 0.5 * (am10 + bm10), 1.0), 0.0)

    adj, econ_close, lag_amount, l1_by_day, oc_by_day = _load_extended_l1(recipe.exchange, days, all_codes, q_spec)
    settled = {
        h: settle_quote_windows(days, all_codes, bid_px, ask_px, bid_ok, ask_ok, adj, econ_close, lag_amount, horizon=h)
        for h in ("m10", "morning", "close")
    }

    src = request["multi_sources"]
    ind_by_day = _load_pit_industries(days, Path(src["industry_root"]), src["industry_manifest_sha"])
    pool_by_day = _load_pit_pools(days, Path(src["components_root"]), src["components_sha"], src["prior_sets"])
    fut_open_by_day, fut_daily_oof = _load_futures_signals_and_daily(
        days, Path(src["futures_root"]), src["futures_manifest_sha"]
    )

    f54_pair = (recipe.f[54][0], recipe.f[54][1])
    dates_l, pools_l, raw_l, s2_l, m10_l, lag_l, eto_l = [], [], [], [], [], [], []
    h_acc = {h: {k: [] for k in ("gross_buy", "gross_sell", "spread_buy", "spread_sell", "maturity", "f5_buy", "f5_sell")}
             for h in ("m10", "morning", "close")}
    stock_oc_valid = {}

    for t, d in enumerate(days):
        raw_df = raw_by_day[d]
        codes_d = raw_df.code.tolist()
        j_arr = np.array([code_to_j[c] for c in codes_d], dtype=np.int32)
        f_am = settled["morning"][d].set_index("code").loc[codes_d]
        keep = f_am.eligible.to_numpy(bool)
        if len(raw_df) >= 100 and int(keep.sum()) < int(0.5 * len(raw_df)):
            raise ValueError(f"{d} 有效股票覆盖异常偏低: {int(keep.sum())}/{len(raw_df)}")

        j_keep = j_arr[keep]
        codes_keep = [c for c, ok in zip(codes_d, keep) if ok]
        x_raw = raw_df.loc[keep, recipe.raw].to_numpy(np.float64)
        e_q = {f: entry_meta[f][t, j_keep] for f in entry_fields}
        l1_d = {k: v[j_keep] for k, v in l1_by_day[d].items()}
        ind_arr = np.array([ind_by_day[d].get(c, "UNKNOWN") for c in codes_keep], dtype=object)
        pool_arr = np.array([pool_by_day[d].get(c, "other") for c in codes_keep], dtype=object)

        x_s2 = build_stage2_features_day(x_raw, f54_pair, e_q, l1_d, ind_arr, pool_arr, fut_open_by_day[d])
        dates_l.append(np.full(len(codes_keep), d, dtype=object))
        pools_l.append(pool_arr)
        raw_l.append(x_raw)
        s2_l.append(x_s2)
        lag_l.append(l1_d["lag_amount"])
        eto_l.append(np.maximum(np.nan_to_num(e_q["window_turnover"], nan=0.0), 0.0))
        stock_oc_valid[d] = oc_by_day[d][j_keep]

        for h in ("m10", "morning", "close"):
            fh = settled[h][d].set_index("code").loc[codes_keep]
            h_acc[h]["gross_buy"].append(fh.gross_buy_bp.to_numpy(np.float64))
            h_acc[h]["gross_sell"].append(fh.gross_sell_bp.to_numpy(np.float64))
            h_acc[h]["spread_buy"].append(fh.spread_buy_bp.to_numpy(np.float64))
            h_acc[h]["spread_sell"].append(fh.spread_sell_bp.to_numpy(np.float64))
            h_acc[h]["maturity"].append(fh.maturity.to_numpy(str))
            h_acc[h]["f5_buy"].append(fh.f5_buy.to_numpy(bool))
            h_acc[h]["f5_sell"].append(fh.f5_sell.to_numpy(bool))

        # 09:41 (m10) 因果可观测状态（仅用 <=09:41 已实现价格和盘口评估是否提前平仓；若 m10 锁死则置0且不允许早退）
        fm10 = settled["m10"][d].set_index("code").loc[codes_keep]
        real_10_b = np.where(~fm10.f5_buy.to_numpy(bool), fm10.gross_buy_bp.to_numpy(np.float64), 0.0)
        real_10_s = np.where(~fm10.f5_sell.to_numpy(bool), fm10.gross_sell_bp.to_numpy(np.float64), 0.0)
        m10_l.append(np.column_stack((
            real_10_b,
            real_10_s,
            m10_imb[t, j_keep],
            m10_spread_bp[t, j_keep],
            x_s2[:, [4, 5, 6, 8, 9, 10, 11, 12]],
        )))

    horizons_out = {
        h: {k: np.concatenate(v) for k, v in fields.items()}
        for h, fields in h_acc.items()
    }
    oof_days = tuple(d for d in days if d >= OOF)
    return MultiHorizonPanel(
        days=days,
        oof_days=oof_days,
        dates=np.concatenate(dates_l).astype(str),
        pools=np.concatenate(pools_l).astype(str),
        raw=np.vstack(raw_l),
        stage2_x=np.vstack(s2_l),
        m10_state=np.vstack(m10_l),
        horizons=horizons_out,
        lag_amount=np.concatenate(lag_l),
        entry_turnover=np.concatenate(eto_l),
        stock_open_to_close_ret=stock_oc_valid,
        futures_daily_ret=fut_daily_oof,
    )


def fit_m10_continuation_oof(
    dates: np.ndarray,
    maturity_am: np.ndarray,
    m10_features: np.ndarray,
    pred_morning: np.ndarray,
    cont_net_target: np.ndarray,
    res_params: dict,
    res_rounds: int,
) -> np.ndarray:
    """因果训练 09:41 -> 11:30 剩余净收益预测树，用于阶段3主动信号反转早退判断。"""
    blocks = folds(dates)
    y_tr = np.clip(cont_net_target, -LABEL_CLIP_BP, LABEL_CLIP_BP)
    out = np.zeros(len(dates), dtype=np.float64)
    for block in blocks:
        first_day = block[0][0]
        if first_day < OOF:
            continue
        tr = np.flatnonzero((dates < first_day) & (maturity_am < first_day) & np.isfinite(pred_morning))
        va = np.arange(block[0][1].start, block[-1][1].stop)
        x_tr = np.column_stack((pred_morning[tr], m10_features[tr]))
        x_va = np.column_stack((pred_morning[va], m10_features[va]))
        tree = _fit(x_tr, y_tr[tr], res_params, res_rounds)
        out[va] = _predict(tree, x_va)
    return out


def run_stages234(request: dict, scratch: Path) -> dict:
    recipe = Recipe(request["exchange"])
    panel = load_multi_horizon_panel(recipe, request, scratch)

    base_params = dict(request["parameters"])
    base_rounds = int(request["rounds"])
    res_params = dict(
        base_params,
        learning_rate=0.04,
        num_leaves=15,
        max_depth=4,
        min_data_in_leaf=600,
        lambda_l2=300.0,
        feature_fraction=0.9,
    )
    res_rounds = 70

    h_am = panel.horizons["morning"]
    h_m10 = panel.horizons["m10"]
    h_pm = panel.horizons["close"]

    # 1. 旧单目标耦合基线 (用于证明卖侧解耦必要性)
    y_mid_old = 0.5 * (h_am["gross_buy"] - h_am["gross_sell"])
    mid_base, _, _ = fit_two_stage_oof(
        panel.dates, h_am["maturity"], panel.raw, panel.stage2_x, y_mid_old,
        base_params, base_rounds, res_params, res_rounds, {},
    )

    # 2. 阶段2：买侧与卖侧各自独立目标 + 防淹没两阶段折外残差提升 ([Base, +2A, +2B, +2C, +2ABC])
    subsets = {"2A": IDX_2A, "2B": IDX_2B, "2C": IDX_2C, "2ABC": IDX_2ABC}
    y_buy_net_am = h_am["gross_buy"] - FEE_BP - h_am["spread_buy"]
    y_sell_net_am = h_am["gross_sell"] - FEE_BP - h_am["spread_sell"]

    buy_base_am, buy_s2_am, buy_imp = fit_two_stage_oof(
        panel.dates, h_am["maturity"], panel.raw, panel.stage2_x, y_buy_net_am,
        base_params, base_rounds, res_params, res_rounds, subsets,
    )
    sell_base_am, sell_s2_am, sell_imp = fit_two_stage_oof(
        panel.dates, h_am["maturity"], panel.raw, panel.stage2_x, y_sell_net_am,
        base_params, base_rounds, res_params, res_rounds, subsets,
    )

    # 收盘 (close 14:57) 对照模型
    y_buy_net_pm = h_pm["gross_buy"] - FEE_BP - h_pm["spread_buy"]
    y_sell_net_pm = h_pm["gross_sell"] - FEE_BP - h_pm["spread_sell"]
    _, buy_s2_pm, _ = fit_two_stage_oof(
        panel.dates, h_pm["maturity"], panel.raw, panel.stage2_x, y_buy_net_pm,
        base_params, base_rounds, res_params, res_rounds, {"2ABC": IDX_2ABC},
    )
    _, sell_s2_pm, _ = fit_two_stage_oof(
        panel.dates, h_pm["maturity"], panel.raw, panel.stage2_x, y_sell_net_pm,
        base_params, base_rounds, res_params, res_rounds, {"2ABC": IDX_2ABC},
    )

    buy_evals = {
        "coupled_old_mid": evaluate_decile_oof(panel.dates, mid_base, h_am["gross_buy"], h_am["spread_buy"]),
        "buy_base_old_features": evaluate_decile_oof(panel.dates, buy_base_am, h_am["gross_buy"], h_am["spread_buy"]),
        **{f"buy_plus_{k}": evaluate_decile_oof(panel.dates, v, h_am["gross_buy"], h_am["spread_buy"])
           for k, v in buy_s2_am.items()},
    }
    sell_evals = {
        "coupled_old_neg_mid": evaluate_decile_oof(panel.dates, -mid_base, h_am["gross_sell"], h_am["spread_sell"]),
        "decoupled_old_features": evaluate_decile_oof(panel.dates, sell_base_am, h_am["gross_sell"], h_am["spread_sell"]),
        **{f"decoupled_plus_{k}": evaluate_decile_oof(panel.dates, v, h_am["gross_sell"], h_am["spread_sell"])
           for k, v in sell_s2_am.items()},
    }

    buy_paired_gain = summary_stats(buy_evals["buy_plus_2ABC"]["daily_net_bp"] - buy_evals["buy_base_old_features"]["daily_net_bp"])
    sell_decouple_gain = summary_stats(sell_evals["decoupled_old_features"]["daily_net_bp"] - sell_evals["coupled_old_neg_mid"]["daily_net_bp"])
    sell_s2_gain = summary_stats(sell_evals["decoupled_plus_2ABC"]["daily_net_bp"] - sell_evals["decoupled_old_features"]["daily_net_bp"])
    sell_total_gain = summary_stats(sell_evals["decoupled_plus_2ABC"]["daily_net_bp"] - sell_evals["coupled_old_neg_mid"]["daily_net_bp"])

    for d_dict in (buy_evals, sell_evals):
        for val in d_dict.values():
            val.pop("daily_net_bp", None)

    # 3. 阶段3：09:41 -> 11:30 因果续持模型、自然成本门槛触发与指数池切片
    cont_buy_target = (h_am["gross_buy"] - h_am["spread_buy"]) - (h_m10["gross_buy"] - h_m10["spread_buy"])
    cont_sell_target = (h_am["gross_sell"] - h_am["spread_sell"]) - (h_m10["gross_sell"] - h_m10["spread_sell"])
    pred_buy_cont = fit_m10_continuation_oof(
        panel.dates, h_am["maturity"], panel.m10_state, buy_s2_am["2ABC"], cont_buy_target, res_params, 50
    )
    pred_sell_cont = fit_m10_continuation_oof(
        panel.dates, h_am["maturity"], panel.m10_state, sell_s2_am["2ABC"], cont_sell_target, res_params, 50
    )

    stage3_report, stage4_streams = evaluate_stage3_triggers_and_pools(
        panel,
        buy_s2_am["2ABC"],
        sell_s2_am["2ABC"],
        pred_buy_cont,
        pred_sell_cont,
        buy_s2_pm["2ABC"],
        sell_s2_pm["2ABC"],
    )

    # 4. 阶段4：1 亿本金合规账户资金结构寻优
    bench_oof = np.array([
        float(np.nanmean(panel.stock_open_to_close_ret[d])) if len(panel.stock_open_to_close_ret[d]) else 0.0
        for d in panel.oof_days
    ], dtype=np.float64)
    stage4_report = evaluate_stage4_capital_structures(stage4_streams, panel.futures_daily_ret, bench_oof)

    return dict(
        market=recipe.exchange,
        days=len(panel.days),
        oof_days=len(panel.oof_days),
        max_date=END,
        eligible_rows=int(len(panel.dates)),
        stage2=dict(
            feature_names=list(ALL_STAGE2_FEATURES),
            buy_ablation=buy_evals,
            sell_ablation=sell_evals,
            paired_deltas_bp=dict(
                buy_2ABC_vs_buy_base=buy_paired_gain,
                sell_decouple_vs_coupled=sell_decouple_gain,
                sell_2ABC_vs_decoupled_base=sell_s2_gain,
                sell_2ABC_vs_coupled_total=sell_total_gain,
            ),
            feature_importance_gain_share=dict(
                buy_2ABC=buy_imp["2ABC"],
                sell_2ABC=sell_imp["2ABC"],
            ),
        ),
        stage3=stage3_report,
        stage4=stage4_report,
    )
