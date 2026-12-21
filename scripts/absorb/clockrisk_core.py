"""Frozen-v8 Q5-vs-Q1 downside/upside risk & ex-ante cost-stratified attribution ('clockrisk' v12).

Preregistered specification (sirui-factor-1221 [clockrisk] v12):
- Completely freezes minutetarget v8 unrounded 13-fold gross return predictions and clockresid v11
  full pre-dedup eligible pools across 5 clocks (09:40, 10:10, 10:40, 13:10, 13:40), exact same
  predicted-gross quintiles (Q5 vs Q1), and exact same two label specs (priced_only & train_mark).
- Zero new models, zero positions, zero threshold tuning, zero clock cherry-picking, zero post-hoc
  volatility filtering, zero SQL, zero per-security exports.
- Primary metric:
    q5_minus_q1_loss_bp = mean(max(-y_Q5, 0)) - mean(max(-y_Q1, 0))   (negative = Q5 has LESS downside loss)
- Exact daily conservation:
    gross_diff == upside_diff - loss_diff
  where upside = max(y, 0), loss = max(-y, 0), gross = upside - loss.
- Sign decomposition per group (Q5, Q1): pos_frac (>0), neg_frac (<0), zero_frac (==0),
  cond_up_bp = mean(y | y > 0), cond_down_loss_bp = mean(-y | y < 0), plus unbought/unclosed
  counts and ex-ante 1-tick costs (1-way 0.01/close5*1e4 and round-trip 2*0.01/(close5+0.01)*1e4).
- Ex-ante cost-stratified matched attribution (checks whether Q5 vs Q1 is merely scale/volatility
  from price/tick differences):
  - Partition full pre-trade eligible pool into 5 equal ex-ante per-tick cost rank strata (s=0..4).
  - Keep original Q5 and Q1 WITHOUT re-ranking.
  - Weight each active stratum by w_s = min(n_{5,s}, n_{1,s}), W = sum(w_s); if W == 0, record missing (None/NaN).
  - Verify exact conservation: strat_gross_diff == strat_upside_diff - strat_loss_diff.
- Daily aggregations (HAC5 across 248 / first 124 / second 124):
  - EW5: equal-weight mean across all 5 clocks.
  - AM3: mean across morning 3 clocks (09:40, 10:10, 10:40).
  - PM2: mean across afternoon 2 clocks (13:10, 13:40).
  - PM2_minus_AM3: daily paired difference PM2 - AM3 (strictly decomposition, no tradability claim).
"""
from __future__ import annotations

import math
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from absorb_core import (
    MIN_CS_STOCKS,
    ORDINARY_SZSE_RE,
    TICK_CNY,
    _fwl_residual_corr,
    check_dev_date,
    newey_west_hac,
    pearson_corr,
    rankdata_average,
)
from clockresid_core import PRED_PTP_EPS, SPEC_NAMES, _clean_nan, _ew_mean
from leadlag_core import (
    CLOCK_LABELS,
    N_CLOCKS,
    compute_execution_arrays,
)
from minutetarget_core import (
    FEATURE_NAMES,
    INIT_TRAIN_DAYS,
    ExpandingClockRidgeState,
    Rolling5mTurnoverHistory,
    build_clock_design,
    build_expanding_folds,
    compute_5m_window_stats,
)

N_COST_STRATA = 5
AM_CLOCK_IDXS: Tuple[int, ...] = (0, 1, 2)
PM_CLOCK_IDXS: Tuple[int, ...] = (3, 4)


def _group_risk_stats(
    y: np.ndarray,
    pre_tick_rt: np.ndarray,
    pre_tick_1w: np.ndarray,
    status_vec: np.ndarray,
) -> Dict[str, object]:
    n = int(y.size)
    if n == 0:
        return {
            "n": 0, "gross_bp": None, "upside_bp": None, "loss_bp": None,
            "pos_frac": None, "neg_frac": None, "zero_frac": None,
            "cond_up_bp": None, "cond_down_loss_bp": None,
            "unbought": 0, "unclosed": 0, "missing": 0,
            "pre_tick_rt_bp": None, "pre_tick_1way_bp": None,
        }
    up = np.maximum(y, 0.0)
    lo = np.maximum(-y, 0.0)
    g_mean = float(np.mean(y))
    u_mean = float(np.mean(up))
    l_mean = float(np.mean(lo))
    if abs(g_mean - (u_mean - l_mean)) > 1e-9:
        raise RuntimeError(f"group risk conservation failed: {g_mean} != {u_mean} - {l_mean}")

    pos_m = y > 0.0
    neg_m = y < 0.0
    zero_m = y == 0.0
    n_pos = int(pos_m.sum())
    n_neg = int(neg_m.sum())
    n_zero = int(zero_m.sum())
    if n_pos + n_neg + n_zero != n:
        raise RuntimeError("sign partition incomplete")

    cond_up = float(np.mean(y[pos_m])) if n_pos > 0 else None
    cond_dn = float(np.mean(-y[neg_m])) if n_neg > 0 else None
    if cond_up is not None and abs((n_pos / n) * cond_up - u_mean) > 1e-8:
        raise RuntimeError("pos_frac * cond_up != upside_bp")
    if cond_dn is not None and abs((n_neg / n) * cond_dn - l_mean) > 1e-8:
        raise RuntimeError("neg_frac * cond_down_loss != loss_bp")

    return {
        "n": n,
        "gross_bp": g_mean,
        "upside_bp": u_mean,
        "loss_bp": l_mean,
        "pos_frac": float(n_pos / n),
        "neg_frac": float(n_neg / n),
        "zero_frac": float(n_zero / n),
        "cond_up_bp": cond_up,
        "cond_down_loss_bp": cond_dn,
        "unbought": int((status_vec == 1).sum()),
        "unclosed": int((status_vec == 2).sum()),
        "missing": int((status_vec == 3).sum()),
        "pre_tick_rt_bp": float(np.mean(pre_tick_rt)),
        "pre_tick_1way_bp": float(np.mean(pre_tick_1w)),
    }


def evaluate_risk_cross_section(
    pred_g: np.ndarray,
    y_gross: np.ndarray,
    pre_tick_rt: np.ndarray,
    pre_tick_1w: np.ndarray,
    cost_stratum: np.ndarray,
    status_vec: np.ndarray,
    code_rank: np.ndarray,
    *,
    min_stocks: int = MIN_CS_STOCKS,
) -> Dict[str, object]:
    """Evaluate Q5 vs Q1 downside/upside risk attribution and ex-ante cost-stratified matched diffs."""
    m = int(pred_g.size)
    nan = float("nan")
    pred_degen = int(m == 0 or float(np.ptp(pred_g)) <= PRED_PTP_EPS)
    if m < min_stocks or pred_degen:
        return {
            "n_eval": m,
            "pred_degenerate": pred_degen,
            "partial_spearman": None,
            "raw_spearman": None,
            "q5_n": 0, "q1_n": 0,
            "q5_gross_bp": None, "q1_gross_bp": None, "q5_minus_q1_gross_bp": None,
            "q5_upside_bp": None, "q1_upside_bp": None, "q5_minus_q1_upside_bp": None,
            "q5_loss_bp": None, "q1_loss_bp": None, "q5_minus_q1_loss_bp": None,
            "q5_pos_frac": None, "q1_pos_frac": None, "q5_minus_q1_pos_frac": None,
            "q5_neg_frac": None, "q1_neg_frac": None, "q5_minus_q1_neg_frac": None,
            "q5_zero_frac": None, "q1_zero_frac": None, "q5_minus_q1_zero_frac": None,
            "q5_cond_up_bp": None, "q1_cond_up_bp": None, "q5_minus_q1_cond_up_bp": None,
            "q5_cond_down_loss_bp": None, "q1_cond_down_loss_bp": None, "q5_minus_q1_cond_down_loss_bp": None,
            "q5_unbought": 0, "q1_unbought": 0, "q5_unclosed": 0, "q1_unclosed": 0,
            "q5_pre_tick_rt_bp": None, "q1_pre_tick_rt_bp": None, "q5_minus_q1_pre_tick_rt_bp": None,
            "q5_pre_tick_1way_bp": None, "q1_pre_tick_1way_bp": None, "q5_minus_q1_pre_tick_1way_bp": None,
            "strat_valid": 0,
            "strat_common_support_n": 0,
            "strat_unmatched_q5_n": 0,
            "strat_unmatched_q1_n": 0,
            "strat_common_support_rate": None,
            "strat_active_strata": 0,
            "strat_q5_loss_bp": None, "strat_q1_loss_bp": None, "strat_loss_diff_bp": None,
            "strat_q5_upside_bp": None, "strat_q1_upside_bp": None, "strat_upside_diff_bp": None,
            "strat_q5_gross_bp": None, "strat_q1_gross_bp": None, "strat_gross_diff_bp": None,
            "strat_pre_tick_rt_diff_bp": None,
            "strat_n5_by_s": [0] * N_COST_STRATA,
            "strat_n1_by_s": [0] * N_COST_STRATA,
            "strat_w_by_s": [0] * N_COST_STRATA,
        }

    # Exact v11 partial & raw Spearman for direct parity check
    rx = rankdata_average(pred_g)
    ry = rankdata_average(y_gross)
    raw_sp = _clean_nan(pearson_corr(rx, ry))
    z_cost = (rankdata_average(pre_tick_rt) - 0.5) / float(m) - 0.5
    design = np.column_stack([np.ones(m, dtype=np.float64), z_cost, z_cost * z_cost])
    part_sp = _clean_nan(_fwl_residual_corr(rx, ry, design))

    # Exact v11 quintile partition (NEVER re-ranked)
    order = np.lexsort((code_rank, pred_g))
    buckets = np.array_split(order, 5)
    q1_idx = buckets[0]
    q5_idx = buckets[4]

    g5 = _group_risk_stats(y_gross[q5_idx], pre_tick_rt[q5_idx], pre_tick_1w[q5_idx], status_vec[q5_idx])
    g1 = _group_risk_stats(y_gross[q1_idx], pre_tick_rt[q1_idx], pre_tick_1w[q1_idx], status_vec[q1_idx])

    gross_diff = float(g5["gross_bp"] - g1["gross_bp"])      # type: ignore[operator]
    upside_diff = float(g5["upside_bp"] - g1["upside_bp"])   # type: ignore[operator]
    loss_diff = float(g5["loss_bp"] - g1["loss_bp"])         # type: ignore[operator]
    if abs(gross_diff - (upside_diff - loss_diff)) > 1e-9:
        raise RuntimeError(f"Q5-Q1 gross != upside - loss: {gross_diff} != {upside_diff} - {loss_diff}")

    def _opt_diff(a: Optional[float], b: Optional[float]) -> Optional[float]:
        if a is None or b is None:
            return None
        return float(a - b)

    # Ex-ante 5-stratum cost matching on original Q5 and Q1 (NO re-ranking!)
    s5 = cost_stratum[q5_idx]
    s1 = cost_stratum[q1_idx]
    y5, y1 = y_gross[q5_idx], y_gross[q1_idx]
    u5, u1 = np.maximum(y5, 0.0), np.maximum(y1, 0.0)
    l5, l1 = np.maximum(-y5, 0.0), np.maximum(-y1, 0.0)
    c5, c1 = pre_tick_rt[q5_idx], pre_tick_rt[q1_idx]

    n5_list: List[int] = []
    n1_list: List[int] = []
    w_list: List[int] = []
    w_sum = 0
    acc_l5 = acc_l1 = acc_u5 = acc_u1 = acc_g5 = acc_g1 = acc_cdiff = 0.0
    active_strata = 0

    for sid in range(N_COST_STRATA):
        m5 = s5 == sid
        m1 = s1 == sid
        c_n5 = int(m5.sum())
        c_n1 = int(m1.sum())
        w_s = min(c_n5, c_n1)
        n5_list.append(c_n5)
        n1_list.append(c_n1)
        w_list.append(w_s)
        if w_s > 0:
            active_strata += 1
            w_sum += w_s
            acc_l5 += w_s * float(np.mean(l5[m5]))
            acc_l1 += w_s * float(np.mean(l1[m1]))
            acc_u5 += w_s * float(np.mean(u5[m5]))
            acc_u1 += w_s * float(np.mean(u1[m1]))
            acc_g5 += w_s * float(np.mean(y5[m5]))
            acc_g1 += w_s * float(np.mean(y1[m1]))
            acc_cdiff += w_s * (float(np.mean(c5[m5])) - float(np.mean(c1[m1])))

    unmatched_q5 = int(g5["n"]) - w_sum
    unmatched_q1 = int(g1["n"]) - w_sum
    min_q_n = min(int(g5["n"]), int(g1["n"]))
    cs_rate = float(w_sum / min_q_n) if min_q_n > 0 else None

    if w_sum > 0:
        st_valid = 1
        st_l5, st_l1 = acc_l5 / w_sum, acc_l1 / w_sum
        st_u5, st_u1 = acc_u5 / w_sum, acc_u1 / w_sum
        st_g5, st_g1 = acc_g5 / w_sum, acc_g1 / w_sum
        st_ld = st_l5 - st_l1
        st_ud = st_u5 - st_u1
        st_gd = st_g5 - st_g1
        st_cd = acc_cdiff / w_sum
        if abs(st_gd - (st_ud - st_ld)) > 1e-9:
            raise RuntimeError(f"stratified conservation failed: {st_gd} != {st_ud} - {st_ld}")
    else:
        st_valid = 0
        st_l5 = st_l1 = st_u5 = st_u1 = st_g5 = st_g1 = st_ld = st_ud = st_gd = st_cd = None

    return {
        "n_eval": m,
        "pred_degenerate": 0,
        "partial_spearman": part_sp,
        "raw_spearman": raw_sp,
        "q5_n": g5["n"], "q1_n": g1["n"],
        "q5_gross_bp": g5["gross_bp"], "q1_gross_bp": g1["gross_bp"], "q5_minus_q1_gross_bp": gross_diff,
        "q5_upside_bp": g5["upside_bp"], "q1_upside_bp": g1["upside_bp"], "q5_minus_q1_upside_bp": upside_diff,
        "q5_loss_bp": g5["loss_bp"], "q1_loss_bp": g1["loss_bp"], "q5_minus_q1_loss_bp": loss_diff,
        "q5_pos_frac": g5["pos_frac"], "q1_pos_frac": g1["pos_frac"], "q5_minus_q1_pos_frac": _opt_diff(g5["pos_frac"], g1["pos_frac"]),
        "q5_neg_frac": g5["neg_frac"], "q1_neg_frac": g1["neg_frac"], "q5_minus_q1_neg_frac": _opt_diff(g5["neg_frac"], g1["neg_frac"]),
        "q5_zero_frac": g5["zero_frac"], "q1_zero_frac": g1["zero_frac"], "q5_minus_q1_zero_frac": _opt_diff(g5["zero_frac"], g1["zero_frac"]),
        "q5_cond_up_bp": g5["cond_up_bp"], "q1_cond_up_bp": g1["cond_up_bp"], "q5_minus_q1_cond_up_bp": _opt_diff(g5["cond_up_bp"], g1["cond_up_bp"]),
        "q5_cond_down_loss_bp": g5["cond_down_loss_bp"], "q1_cond_down_loss_bp": g1["cond_down_loss_bp"],
        "q5_minus_q1_cond_down_loss_bp": _opt_diff(g5["cond_down_loss_bp"], g1["cond_down_loss_bp"]),
        "q5_unbought": g5["unbought"], "q1_unbought": g1["unbought"],
        "q5_unclosed": g5["unclosed"], "q1_unclosed": g1["unclosed"],
        "q5_pre_tick_rt_bp": g5["pre_tick_rt_bp"], "q1_pre_tick_rt_bp": g1["pre_tick_rt_bp"],
        "q5_minus_q1_pre_tick_rt_bp": _opt_diff(g5["pre_tick_rt_bp"], g1["pre_tick_rt_bp"]),
        "q5_pre_tick_1way_bp": g5["pre_tick_1way_bp"], "q1_pre_tick_1way_bp": g1["pre_tick_1way_bp"],
        "q5_minus_q1_pre_tick_1way_bp": _opt_diff(g5["pre_tick_1way_bp"], g1["pre_tick_1way_bp"]),
        "strat_valid": st_valid,
        "strat_common_support_n": w_sum,
        "strat_unmatched_q5_n": unmatched_q5,
        "strat_unmatched_q1_n": unmatched_q1,
        "strat_common_support_rate": cs_rate,
        "strat_active_strata": active_strata,
        "strat_q5_loss_bp": st_l5, "strat_q1_loss_bp": st_l1, "strat_loss_diff_bp": st_ld,
        "strat_q5_upside_bp": st_u5, "strat_q1_upside_bp": st_u1, "strat_upside_diff_bp": st_ud,
        "strat_q5_gross_bp": st_g5, "strat_q1_gross_bp": st_g1, "strat_gross_diff_bp": st_gd,
        "strat_pre_tick_rt_diff_bp": st_cd,
        "strat_n5_by_s": n5_list,
        "strat_n1_by_s": n1_list,
        "strat_w_by_s": w_list,
    }


AGG_METRIC_KEYS: Tuple[str, ...] = (
    "partial_spearman", "raw_spearman",
    "q5_gross_bp", "q1_gross_bp", "q5_minus_q1_gross_bp",
    "q5_upside_bp", "q1_upside_bp", "q5_minus_q1_upside_bp",
    "q5_loss_bp", "q1_loss_bp", "q5_minus_q1_loss_bp",
    "q5_pos_frac", "q1_pos_frac", "q5_minus_q1_pos_frac",
    "q5_neg_frac", "q1_neg_frac", "q5_minus_q1_neg_frac",
    "q5_zero_frac", "q1_zero_frac", "q5_minus_q1_zero_frac",
    "q5_cond_up_bp", "q1_cond_up_bp", "q5_minus_q1_cond_up_bp",
    "q5_cond_down_loss_bp", "q1_cond_down_loss_bp", "q5_minus_q1_cond_down_loss_bp",
    "q5_pre_tick_rt_bp", "q1_pre_tick_rt_bp", "q5_minus_q1_pre_tick_rt_bp",
    "q5_pre_tick_1way_bp", "q1_pre_tick_1way_bp", "q5_minus_q1_pre_tick_1way_bp",
    "strat_common_support_rate",
    "strat_q5_loss_bp", "strat_q1_loss_bp", "strat_loss_diff_bp",
    "strat_q5_upside_bp", "strat_q1_upside_bp", "strat_upside_diff_bp",
    "strat_q5_gross_bp", "strat_q1_gross_bp", "strat_gross_diff_bp",
    "strat_pre_tick_rt_diff_bp",
)


def process_clockrisk_day(
    day: str,
    codes: Sequence[str],
    open_: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    volume: np.ndarray,
    turnover: np.ndarray,
    turn_hist: Rolling5mTurnoverHistory,
    ridge_state: ExpandingClockRidgeState,
    *,
    stage: str,
    fold_id: Optional[int] = None,
    coefs_gross: Optional[Sequence[np.ndarray]] = None,
) -> Optional[Dict[str, object]]:
    """Process one day strictly causally on frozen v8 predictions for risk attribution v12."""
    if stage not in ("warmup", "train_only", "eval"):
        raise ValueError(f"invalid stage: {stage!r}")
    check_dev_date(day, allow_warmup=(stage == "warmup"))
    n_stocks = len(codes)
    if open_.shape != (n_stocks, 240):
        raise ValueError(f"unexpected minute matrix shape {open_.shape}")
    if len(set(codes)) != n_stocks:
        raise ValueError(f"duplicate stock codes on {day}")
    for c in codes:
        if not ORDINARY_SZSE_RE.match(c):
            raise ValueError(f"non-ordinary SZSE code on {day}: {c}")

    stock_ids = turn_hist.map_codes(codes)
    wstats = compute_5m_window_stats(open_, high, low, close, volume, turnover)

    if stage == "warmup":
        turn_hist.update(stock_ids, wstats["turn5"])
        return None

    hist_med, hist_cnt = turn_hist.query_median(stock_ids)
    turn_hist.update(stock_ids, wstats["turn5"])

    exec_arr = compute_execution_arrays(volume, turnover, close)
    clock_designs = [build_clock_design(wstats, hist_med, hist_cnt, k) for k in range(N_CLOCKS)]

    if stage == "train_only":
        for k in range(N_CLOCKS):
            elig_idx, X, _ = clock_designs[k]
            ridge_state.add_day_clock(k, X, elig_idx, exec_arr)
        ridge_state.days_accumulated += 1
        return None

    assert coefs_gross is not None and fold_id is not None
    code_rank_all = np.argsort(np.argsort(list(codes))) if n_stocks else np.empty(0, dtype=np.int32)

    clocks_rec: Dict[str, Dict[str, object]] = {}
    elig_sum = priced_sum = unb_sum = unc_sum = unc_mk_sum = miss_sum = 0
    elig_q5_unb_sum = elig_q5_unc_sum = elig_q5_mis_sum = 0
    elig_q1_unb_sum = elig_q1_unc_sum = elig_q1_mis_sum = 0

    for k in range(N_CLOCKS):
        elig_idx, X, pre_tick_rt = clock_designs[k]
        n_e = int(elig_idx.size)
        elig_sum += n_e
        pred_g = X @ coefs_gross[k] if n_e > 0 else np.empty(0, dtype=np.float64)

        if n_e > 0:
            c5_e = wstats["close5"][elig_idx, k]
            pre_tick_1w = (TICK_CNY / c5_e) * 1e4
            cr_e = code_rank_all[elig_idx]
            st = exec_arr["status"][elig_idx, k]
            gc = exec_arr["gross_c"][elig_idx, k]
            gm = exec_arr["gross_m"][elig_idx, k]

            # Strictly EX-ANTE 5 equal-sized cost-rank strata on the full eligible pool!
            cost_order_elig = np.lexsort((cr_e, pre_tick_rt))
            cost_stratum_elig = np.empty(n_e, dtype=np.int8)
            for s_id, grp in enumerate(np.array_split(cost_order_elig, N_COST_STRATA)):
                cost_stratum_elig[grp] = s_id

            # Full pre-trade eligible Q5/Q1 execution-availability counts (unbought/unclosed/missing)
            if n_e >= MIN_CS_STOCKS and float(np.ptp(pred_g)) > PRED_PTP_EPS:
                ord_e = np.lexsort((cr_e, pred_g))
                b_e = np.array_split(ord_e, 5)
                st_e1, st_e5 = st[b_e[0]], st[b_e[4]]
                eq5_unb, eq5_unc, eq5_mis = int((st_e5 == 1).sum()), int((st_e5 == 2).sum()), int((st_e5 == 3).sum())
                eq1_unb, eq1_unc, eq1_mis = int((st_e1 == 1).sum()), int((st_e1 == 2).sum()), int((st_e1 == 3).sum())
            else:
                eq5_unb = eq5_unc = eq5_mis = eq1_unb = eq1_unc = eq1_mis = 0

            is_priced = st == 0
            is_unb = st == 1
            is_unc = st == 2
            is_miss = st == 3
            is_unc_ok = is_unc & np.isfinite(gm)
            is_train_ok = is_priced | is_unb | is_unc_ok

            n_pr, n_ub, n_uc, n_uc_ok, n_ms = (
                int(is_priced.sum()), int(is_unb.sum()), int(is_unc.sum()), int(is_unc_ok.sum()), int(is_miss.sum())
            )
            if n_pr + n_ub + n_uc + n_ms != n_e:
                raise RuntimeError(f"coverage partition failed on {day} c{k}")
            priced_sum += n_pr; unb_sum += n_ub; unc_sum += n_uc; unc_mk_sum += n_uc_ok; miss_sum += n_ms
            elig_q5_unb_sum += eq5_unb; elig_q5_unc_sum += eq5_unc; elig_q5_mis_sum += eq5_mis
            elig_q1_unb_sum += eq1_unb; elig_q1_unc_sum += eq1_unc; elig_q1_mis_sum += eq1_mis

            r_priced = evaluate_risk_cross_section(
                pred_g[is_priced], gc[is_priced], pre_tick_rt[is_priced], pre_tick_1w[is_priced],
                cost_stratum_elig[is_priced], st[is_priced], cr_e[is_priced],
            )
            y_tm = np.where(is_priced, gc, np.where(is_unb, 0.0, np.where(is_unc_ok, gm, np.nan)))
            r_train = evaluate_risk_cross_section(
                pred_g[is_train_ok], y_tm[is_train_ok], pre_tick_rt[is_train_ok], pre_tick_1w[is_train_ok],
                cost_stratum_elig[is_train_ok], st[is_train_ok], cr_e[is_train_ok],
            )
        else:
            n_pr = n_ub = n_uc = n_uc_ok = n_ms = 0
            eq5_unb = eq5_unc = eq5_mis = eq1_unb = eq1_unc = eq1_mis = 0
            ef = np.empty(0, dtype=np.float64)
            ei = np.empty(0, dtype=np.int8)
            r_priced = evaluate_risk_cross_section(ef, ef, ef, ef, ei, ei, np.empty(0, dtype=np.int32))
            r_train = evaluate_risk_cross_section(ef, ef, ef, ef, ei, ei, np.empty(0, dtype=np.int32))

        cov = {
            "n_elig": n_e, "n_priced": n_pr, "n_unbought": n_ub, "n_unclosed": n_uc,
            "n_unclosed_markable": n_uc_ok, "n_missing": n_ms,
            "n_train_excluded": n_e - (n_pr + n_ub + n_uc_ok),
            "elig_q5_unbought": eq5_unb, "elig_q5_unclosed": eq5_unc, "elig_q5_missing": eq5_mis,
            "elig_q1_unbought": eq1_unb, "elig_q1_unclosed": eq1_unc, "elig_q1_missing": eq1_mis,
        }
        clocks_rec[f"c{k}"] = {
            "clock": k, "label": CLOCK_LABELS[k],
            "coverage": cov,
            "priced_only": r_priced,
            "train_mark": r_train,
        }

    # Accumulate v8 mature labels AFTER evaluation (strictly identical to v8/v11)
    for k in range(N_CLOCKS):
        elig_idx, X, _ = clock_designs[k]
        ridge_state.add_day_clock(k, X, elig_idx, exec_arr)
    ridge_state.days_accumulated += 1

    # Daily aggregations: EW5, AM3 (c0..c2), PM2 (c3..c4), PM2_minus_AM3
    daily_ew5: Dict[str, Dict[str, object]] = {}
    daily_am3: Dict[str, Dict[str, object]] = {}
    daily_pm2: Dict[str, Dict[str, object]] = {}
    daily_pm_minus_am: Dict[str, Dict[str, object]] = {}

    for sp in SPEC_NAMES:
        ew_b: Dict[str, object] = {
            "n_eval_sum": int(sum(int(clocks_rec[f"c{k}"][sp]["n_eval"]) for k in range(N_CLOCKS))),
            "strat_valid_clocks": int(sum(int(clocks_rec[f"c{k}"][sp]["strat_valid"]) for k in range(N_CLOCKS))),
            "strat_common_support_sum": int(sum(int(clocks_rec[f"c{k}"][sp]["strat_common_support_n"]) for k in range(N_CLOCKS))),
            "strat_unmatched_q5_sum": int(sum(int(clocks_rec[f"c{k}"][sp]["strat_unmatched_q5_n"]) for k in range(N_CLOCKS))),
            "strat_unmatched_q1_sum": int(sum(int(clocks_rec[f"c{k}"][sp]["strat_unmatched_q1_n"]) for k in range(N_CLOCKS))),
            "q5_unbought_sum": int(sum(int(clocks_rec[f"c{k}"][sp]["q5_unbought"]) for k in range(N_CLOCKS))),
            "q1_unbought_sum": int(sum(int(clocks_rec[f"c{k}"][sp]["q1_unbought"]) for k in range(N_CLOCKS))),
            "q5_unclosed_sum": int(sum(int(clocks_rec[f"c{k}"][sp]["q5_unclosed"]) for k in range(N_CLOCKS))),
            "q1_unclosed_sum": int(sum(int(clocks_rec[f"c{k}"][sp]["q1_unclosed"]) for k in range(N_CLOCKS))),
        }
        am_b: Dict[str, object] = {}
        pm_b: Dict[str, object] = {}
        d_b: Dict[str, object] = {}
        for mk in AGG_METRIC_KEYS:
            v_ew = _ew_mean([clocks_rec[f"c{k}"][sp][mk] for k in range(N_CLOCKS)])  # type: ignore[arg-type]
            v_am = _ew_mean([clocks_rec[f"c{k}"][sp][mk] for k in AM_CLOCK_IDXS])   # type: ignore[arg-type]
            v_pm = _ew_mean([clocks_rec[f"c{k}"][sp][mk] for k in PM_CLOCK_IDXS])   # type: ignore[arg-type]
            ew_b[mk] = v_ew
            am_b[mk] = v_am
            pm_b[mk] = v_pm
            d_b[mk] = (float(v_pm - v_am) if (v_pm is not None and v_am is not None) else None)
        # Verify exact conservation on EW5 and PM2-AM3
        for blk, name in ((ew_b, "ew5"), (d_b, "pm2-am3")):
            if blk["q5_minus_q1_gross_bp"] is not None:
                if abs(float(blk["q5_minus_q1_gross_bp"]) - (float(blk["q5_minus_q1_upside_bp"]) - float(blk["q5_minus_q1_loss_bp"]))) > 1e-9:
                    raise RuntimeError(f"daily {name} conservation failed on {day} {sp}")
            if blk["strat_gross_diff_bp"] is not None:
                if abs(float(blk["strat_gross_diff_bp"]) - (float(blk["strat_upside_diff_bp"]) - float(blk["strat_loss_diff_bp"]))) > 1e-9:
                    raise RuntimeError(f"daily {name} stratified conservation failed on {day} {sp}")

        daily_ew5[sp] = ew_b
        daily_am3[sp] = am_b
        daily_pm2[sp] = pm_b
        daily_pm_minus_am[sp] = d_b

    return {
        "date": day,
        "fold": int(fold_id),
        "pool_stocks": int(n_stocks),
        "coverage": {
            "n_elig_sum": elig_sum, "n_priced_sum": priced_sum, "n_unbought_sum": unb_sum,
            "n_unclosed_sum": unc_sum, "n_unclosed_markable_sum": unc_mk_sum, "n_missing_sum": miss_sum,
            "elig_q5_unbought_sum": elig_q5_unb_sum, "elig_q5_unclosed_sum": elig_q5_unc_sum, "elig_q5_missing_sum": elig_q5_mis_sum,
            "elig_q1_unbought_sum": elig_q1_unb_sum, "elig_q1_unclosed_sum": elig_q1_unc_sum, "elig_q1_missing_sum": elig_q1_mis_sum,
        },
        "daily_ew5": daily_ew5,
        "daily_am3": daily_am3,
        "daily_pm2": daily_pm2,
        "daily_pm2_minus_am3": daily_pm_minus_am,
        "clocks": clocks_rec,
    }


def flatten_clockrisk_day(rec: Mapping[str, object]) -> Dict[str, object]:
    row: Dict[str, object] = {
        "date": rec["date"], "fold": rec["fold"], "pool_stocks": rec["pool_stocks"],
    }
    for k, v in rec["coverage"].items():  # type: ignore[union-attr]
        row[f"cov__{k}"] = v
    for grp_name in ("daily_ew5", "daily_am3", "daily_pm2", "daily_pm2_minus_am3"):
        pfx = grp_name.replace("daily_", "")
        for sp in SPEC_NAMES:
            for mk, mv in rec[grp_name][sp].items():  # type: ignore[index]
                row[f"{pfx}__{sp}__{mk}"] = mv
    clk_keys = (
        "n_eval", "partial_spearman", "raw_spearman",
        "q5_n", "q1_n", "q5_gross_bp", "q1_gross_bp", "q5_minus_q1_gross_bp",
        "q5_upside_bp", "q1_upside_bp", "q5_minus_q1_upside_bp",
        "q5_loss_bp", "q1_loss_bp", "q5_minus_q1_loss_bp",
        "q5_pos_frac", "q1_pos_frac", "q5_neg_frac", "q1_neg_frac", "q5_zero_frac", "q1_zero_frac",
        "q5_cond_up_bp", "q1_cond_up_bp", "q5_cond_down_loss_bp", "q1_cond_down_loss_bp",
        "q5_unbought", "q1_unbought", "q5_unclosed", "q1_unclosed",
        "q5_pre_tick_rt_bp", "q1_pre_tick_rt_bp", "q5_pre_tick_1way_bp", "q1_pre_tick_1way_bp",
        "strat_valid", "strat_common_support_n", "strat_unmatched_q5_n", "strat_unmatched_q1_n",
        "strat_common_support_rate", "strat_active_strata",
        "strat_loss_diff_bp", "strat_upside_diff_bp", "strat_gross_diff_bp", "strat_pre_tick_rt_diff_bp",
    )
    for k in range(N_CLOCKS):
        ck = rec["clocks"][f"c{k}"]  # type: ignore[index]
        for cf, cv in ck["coverage"].items():
            row[f"c{k}__cov__{cf}"] = cv
        for sp in SPEC_NAMES:
            for mk in clk_keys:
                row[f"c{k}__{sp}__{mk}"] = ck[sp][mk]
    return row


def summarize_clockrisk_slice(records: Sequence[Mapping[str, object]]) -> Dict[str, object]:
    n_days = len(records)

    def _arr(fn) -> np.ndarray:
        vals = [fn(r) for r in records]
        return np.array([np.nan if v is None else float(v) for v in vals], dtype=np.float64)

    def _pack_group(grp_key: str) -> Dict[str, object]:
        out: Dict[str, object] = {}
        for sp in SPEC_NAMES:
            hac = {mk: newey_west_hac(_arr(lambda r, g=grp_key, s=sp, f=mk: r[g][s][f]), hac_lag=5) for mk in AGG_METRIC_KEYS}
            blk: Dict[str, object] = {"hac5": hac}
            if grp_key == "daily_ew5":
                blk["totals"] = {
                    "n_eval_sum": int(sum(int(r[grp_key][sp]["n_eval_sum"]) for r in records)),
                    "strat_valid_clock_days": int(sum(int(r[grp_key][sp]["strat_valid_clocks"]) for r in records)),
                    "strat_common_support_sum": int(sum(int(r[grp_key][sp]["strat_common_support_sum"]) for r in records)),
                    "strat_unmatched_q5_sum": int(sum(int(r[grp_key][sp]["strat_unmatched_q5_sum"]) for r in records)),
                    "strat_unmatched_q1_sum": int(sum(int(r[grp_key][sp]["strat_unmatched_q1_sum"]) for r in records)),
                    "q5_unbought_sum": int(sum(int(r[grp_key][sp]["q5_unbought_sum"]) for r in records)),
                    "q1_unbought_sum": int(sum(int(r[grp_key][sp]["q1_unbought_sum"]) for r in records)),
                    "q5_unclosed_sum": int(sum(int(r[grp_key][sp]["q5_unclosed_sum"]) for r in records)),
                    "q1_unclosed_sum": int(sum(int(r[grp_key][sp]["q1_unclosed_sum"]) for r in records)),
                }
            out[sp] = blk
        return out

    cov_tot = {
        k: int(sum(int(r["coverage"][k]) for r in records))
        for k in (
            "n_elig_sum", "n_priced_sum", "n_unbought_sum", "n_unclosed_sum",
            "n_unclosed_markable_sum", "n_missing_sum",
            "elig_q5_unbought_sum", "elig_q5_unclosed_sum", "elig_q5_missing_sum",
            "elig_q1_unbought_sum", "elig_q1_unclosed_sum", "elig_q1_missing_sum",
        )
    }

    clocks_summary: Dict[str, Dict[str, object]] = {}
    for k in range(N_CLOCKS):
        ck = f"c{k}"
        c_cov = {
            f: int(sum(int(r["clocks"][ck]["coverage"][f]) for r in records))
            for f in ("n_elig", "n_priced", "n_unbought", "n_unclosed", "n_missing",
                      "elig_q5_unbought", "elig_q5_unclosed", "elig_q1_unbought", "elig_q1_unclosed")
        }
        sp_blks: Dict[str, object] = {}
        for sp in SPEC_NAMES:
            hac = {mk: newey_west_hac(_arr(lambda r, c=ck, s=sp, f=mk: r["clocks"][c][s][f]), hac_lag=5) for mk in AGG_METRIC_KEYS}
            n5_s = [int(sum(int(r["clocks"][ck][sp]["strat_n5_by_s"][sid]) for r in records)) for sid in range(N_COST_STRATA)]
            n1_s = [int(sum(int(r["clocks"][ck][sp]["strat_n1_by_s"][sid]) for r in records)) for sid in range(N_COST_STRATA)]
            w_s = [int(sum(int(r["clocks"][ck][sp]["strat_w_by_s"][sid]) for r in records)) for sid in range(N_COST_STRATA)]
            sp_blks[sp] = {
                "totals": {
                    "n_eval_total": int(sum(int(r["clocks"][ck][sp]["n_eval"]) for r in records)),
                    "q5_n_total": int(sum(int(r["clocks"][ck][sp]["q5_n"]) for r in records)),
                    "q1_n_total": int(sum(int(r["clocks"][ck][sp]["q1_n"]) for r in records)),
                    "strat_valid_days": int(sum(int(r["clocks"][ck][sp]["strat_valid"]) for r in records)),
                    "strat_common_support_total": int(sum(int(r["clocks"][ck][sp]["strat_common_support_n"]) for r in records)),
                    "strat_unmatched_q5_total": int(sum(int(r["clocks"][ck][sp]["strat_unmatched_q5_n"]) for r in records)),
                    "strat_unmatched_q1_total": int(sum(int(r["clocks"][ck][sp]["strat_unmatched_q1_n"]) for r in records)),
                    "strat_n5_by_s": n5_s,
                    "strat_n1_by_s": n1_s,
                    "strat_w_by_s": w_s,
                },
                "hac5": hac,
            }
        clocks_summary[ck] = {
            "label": CLOCK_LABELS[k],
            "coverage": c_cov,
            "priced_only": sp_blks["priced_only"],
            "train_mark": sp_blks["train_mark"],
        }

    return {
        "n_days": n_days,
        "date_start": records[0]["date"] if records else None,
        "date_end": records[-1]["date"] if records else None,
        "pool_stock_days": int(sum(int(r["pool_stocks"]) for r in records)),
        "coverage": cov_tot,
        "daily_ew5": _pack_group("daily_ew5"),
        "daily_am3": _pack_group("daily_am3"),
        "daily_pm2": _pack_group("daily_pm2"),
        "daily_pm2_minus_am3": _pack_group("daily_pm2_minus_am3"),
        "clocks": clocks_summary,
    }
