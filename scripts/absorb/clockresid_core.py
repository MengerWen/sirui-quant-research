"""Within-clock cross-sectional directional diagnostic on frozen v8 gross forecasts ('clockresid' v11).

Preregistered specification (sirui-factor-1221 [clockresid] v11):
- Completely freezes minutetarget v8 (wip/t0live-minutetarget@17e2be30e):
  20d warmup + 60d init train + 13 expanding folds (248 eval days), 5 fixed clocks
  (09:40, 10:10, 10:40, 13:10, 13:40), unrounded exact float64 v8 gross return ridge
  coefficients, same common pre-trade eligible pool BEFORE any intraday arm deduplication.
- Zero model retraining, zero threshold tuning, zero new portfolio construction, zero SQL.
- Two label specifications on the full pre-trade eligible pool (never pre-dropping future):
  1) priced_only (PRIMARY): pairs with valid entry volume (b7) and exit volume (b22)
     (status == 0), target = raw VWAP gross return (exit_vwap / entry_vwap - 1) * 1e4 (bp).
  2) train_mark (SENSITIVITY): v8 training label convention on the same full eligible pool
     (status == 0 -> gross_c, unbought status == 1 -> 0.0, markable unclosed status == 2 ->
     (exit_close / entry_vwap - 1) * 1e4, missing/unmarkable excluded & counted explicitly).
- Cross-sectional diagnostics per (day, clock) and daily equal-weight across the 5 clocks (HAC5):
  - PRIMARY: partial Spearman of (pred_gross_bp, realized_gross_bp) controlling [1, z_cost, z_cost^2],
    where z_cost is the centered average-tie rank of ex-ante per-tick cost (2*0.01/(close5+0.01)*1e4).
  - AUX 1: raw Spearman of (pred_gross_bp, realized_gross_bp).
  - AUX 2: Q5 - Q1 realized gross return spread (bp) sorted by pred_gross_bp (strictly cross-sectional
    gross dispersion diagnostic; NOT tradable net return).
  - AUX 3: pool mean bias (mean_pred_bp - mean_real_bp, abs bias).
  - AUX 4: within-clock demeaned MSE change vs zero forecast:
      delta_mse_dm_bp2 = mean((y_dm - pred_dm)^2) - mean(y_dm^2)   (negative = improvement)
    plus cross-sectional demeaned R^2 (cs_r2_dm) and total MSE change (delta_mse_total_bp2).
"""
from __future__ import annotations

import math
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from absorb_core import (
    FEE_TAX_BP,
    MIN_CS_STOCKS,
    ORDINARY_SZSE_RE,
    TOP_BUDGET,
    _fwl_residual_corr,
    check_dev_date,
    newey_west_hac,
    pearson_corr,
    rankdata_average,
)
from leadlag_core import (
    CLOCK_BUDGET,
    CLOCK_LABELS,
    N_CLOCKS,
    _eval_picks,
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

SPEC_NAMES: Tuple[str, ...] = ("priced_only", "train_mark")
PRED_PTP_EPS = 1e-12


def evaluate_cross_section(
    pred_g: np.ndarray,
    y_gross: np.ndarray,
    pre_tick_bp: np.ndarray,
    code_rank: np.ndarray,
    *,
    min_stocks: int = MIN_CS_STOCKS,
) -> Dict[str, object]:
    """Compute partial/raw Spearman, Q5-Q1 gross spread, mean bias, and demeaned MSE diagnostics."""
    m = int(pred_g.size)
    nan = float("nan")
    if m == 0:
        return {
            "n_eval": 0,
            "pred_degenerate": 1,
            "partial_valid": 0,
            "partial_spearman": nan,
            "raw_spearman": nan,
            "q5_minus_q1_gross_bp": nan,
            "q5_gross_bp": nan,
            "q1_gross_bp": nan,
            "q5_pred_bp": nan,
            "q1_pred_bp": nan,
            "mean_pred_bp": nan,
            "mean_real_bp": nan,
            "mean_bias_bp": nan,
            "abs_mean_bias_bp": nan,
            "pred_std_bp": nan,
            "real_std_bp": nan,
            "mse_dm_zero_bp2": nan,
            "mse_dm_model_bp2": nan,
            "delta_mse_dm_bp2": nan,
            "cs_r2_dm": nan,
            "delta_mse_total_bp2": nan,
        }

    if not (np.all(np.isfinite(pred_g)) and np.all(np.isfinite(y_gross)) and np.all(np.isfinite(pre_tick_bp))):
        raise RuntimeError("evaluate_cross_section requires finite arrays")

    mean_p = float(np.mean(pred_g))
    mean_y = float(np.mean(y_gross))
    bias = mean_p - mean_y
    p_dm = pred_g - mean_p
    y_dm = y_gross - mean_y
    mse_dm_0 = float(np.mean(y_dm * y_dm))
    mse_dm_mod = float(np.mean((y_dm - p_dm) ** 2))
    delta_mse_dm = mse_dm_mod - mse_dm_0
    cs_r2_dm = float(1.0 - mse_dm_mod / mse_dm_0) if mse_dm_0 > 1e-18 else nan
    mse_tot_0 = float(np.mean(y_gross * y_gross))
    mse_tot_mod = float(np.mean((y_gross - pred_g) ** 2))
    delta_mse_tot = mse_tot_mod - mse_tot_0
    p_std = float(np.std(pred_g, ddof=1)) if m > 1 else 0.0
    y_std = float(np.std(y_gross, ddof=1)) if m > 1 else 0.0

    pred_degen = int(float(np.ptp(pred_g)) <= PRED_PTP_EPS)
    if m < min_stocks or pred_degen:
        return {
            "n_eval": m,
            "pred_degenerate": pred_degen,
            "partial_valid": 0,
            "partial_spearman": nan,
            "raw_spearman": nan,
            "q5_minus_q1_gross_bp": nan,
            "q5_gross_bp": nan,
            "q1_gross_bp": nan,
            "q5_pred_bp": nan,
            "q1_pred_bp": nan,
            "mean_pred_bp": mean_p,
            "mean_real_bp": mean_y,
            "mean_bias_bp": bias,
            "abs_mean_bias_bp": abs(bias),
            "pred_std_bp": p_std,
            "real_std_bp": y_std,
            "mse_dm_zero_bp2": mse_dm_0,
            "mse_dm_model_bp2": mse_dm_mod,
            "delta_mse_dm_bp2": delta_mse_dm,
            "cs_r2_dm": cs_r2_dm,
            "delta_mse_total_bp2": delta_mse_tot,
        }

    rx = rankdata_average(pred_g)
    ry = rankdata_average(y_gross)
    raw_sp = pearson_corr(rx, ry)

    z_cost = (rankdata_average(pre_tick_bp) - 0.5) / float(m) - 0.5
    design = np.column_stack([np.ones(m, dtype=np.float64), z_cost, z_cost * z_cost])
    part_sp = _fwl_residual_corr(rx, ry, design)

    # Quintiles sorted ascending by pred_g (deterministic code_rank tie-break)
    order = np.lexsort((code_rank, pred_g))
    buckets = np.array_split(order, 5)
    q1_idx = buckets[0]
    q5_idx = buckets[4]
    q1_g = float(np.mean(y_gross[q1_idx]))
    q5_g = float(np.mean(y_gross[q5_idx]))
    q1_p = float(np.mean(pred_g[q1_idx]))
    q5_p = float(np.mean(pred_g[q5_idx]))

    return {
        "n_eval": m,
        "pred_degenerate": 0,
        "partial_valid": 1 if math.isfinite(part_sp) else 0,
        "partial_spearman": part_sp,
        "raw_spearman": raw_sp,
        "q5_minus_q1_gross_bp": q5_g - q1_g,
        "q5_gross_bp": q5_g,
        "q1_gross_bp": q1_g,
        "q5_pred_bp": q5_p,
        "q1_pred_bp": q1_p,
        "mean_pred_bp": mean_p,
        "mean_real_bp": mean_y,
        "mean_bias_bp": bias,
        "abs_mean_bias_bp": abs(bias),
        "pred_std_bp": p_std,
        "real_std_bp": y_std,
        "mse_dm_zero_bp2": mse_dm_0,
        "mse_dm_model_bp2": mse_dm_mod,
        "delta_mse_dm_bp2": delta_mse_dm,
        "cs_r2_dm": cs_r2_dm,
        "delta_mse_total_bp2": delta_mse_tot,
    }


def _clean_nan(v: object) -> object:
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def _ew_mean(vals: Sequence[float]) -> Optional[float]:
    fin = [float(x) for x in vals if x is not None and math.isfinite(float(x))]
    return float(np.mean(fin)) if fin else None


def process_clockresid_day(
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
    """Process one day strictly causally, evaluating full pre-dedup eligible pools on frozen v8 gross forecasts."""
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

    # Also compute v8 buy-side Arm B (gross-sorted), Arm C, Arm A for daily parity check
    sel_b: set = set()
    sel_c: set = set()
    sel_a: set = set()
    picks_b: List[Tuple[int, int]] = []
    picks_c: List[Tuple[int, int]] = []
    picks_a: List[Tuple[int, int]] = []

    clocks_rec: Dict[str, Dict[str, object]] = {}
    elig_sum = 0
    priced_sum = 0
    unb_sum = 0
    unc_sum = 0
    unc_mark_sum = 0
    miss_sum = 0

    for k in range(N_CLOCKS):
        elig_idx, X, pre_tick_bp = clock_designs[k]
        n_e = int(elig_idx.size)
        elig_sum += n_e
        pred_g = X @ coefs_gross[k] if n_e > 0 else np.empty(0, dtype=np.float64)

        # Coverage breakdown on FULL eligible pool BEFORE any arm dedup
        if n_e > 0:
            st = exec_arr["status"][elig_idx, k]
            gc = exec_arr["gross_c"][elig_idx, k]
            gm = exec_arr["gross_m"][elig_idx, k]
            cr_e = code_rank_all[elig_idx]

            is_priced = st == 0
            is_unb = st == 1
            is_unc = st == 2
            is_miss = st == 3
            is_unc_ok = is_unc & np.isfinite(gm)
            is_train_ok = is_priced | is_unb | is_unc_ok

            n_pr = int(is_priced.sum())
            n_ub = int(is_unb.sum())
            n_uc = int(is_unc.sum())
            n_uc_ok = int(is_unc_ok.sum())
            n_ms = int(is_miss.sum())
            if n_pr + n_ub + n_uc + n_ms != n_e:
                raise RuntimeError(f"coverage partition failed on {day} c{k}")

            priced_sum += n_pr
            unb_sum += n_ub
            unc_sum += n_uc
            unc_mark_sum += n_uc_ok
            miss_sum += n_ms

            # 1) Primary spec: priced_only (status == 0)
            m_priced = evaluate_cross_section(
                pred_g[is_priced], gc[is_priced], pre_tick_bp[is_priced], cr_e[is_priced]
            )
            # 2) Sensitivity spec: train_mark (unbought=0, unclosed=mark_close, missing excluded)
            y_tm = np.where(is_priced, gc, np.where(is_unb, 0.0, np.where(is_unc_ok, gm, np.nan)))
            m_train = evaluate_cross_section(
                pred_g[is_train_ok], y_tm[is_train_ok], pre_tick_bp[is_train_ok], cr_e[is_train_ok]
            )

            # v8 parity picks (Arm B gross-ranked, Arm C gross-minus-cost, Arm A low-cost)
            score_c = pred_g - (FEE_TAX_BP + pre_tick_bp)
            score_a = -pre_tick_bp
            for sel_set, picks_list, sc_vec in (
                (sel_b, picks_b, pred_g),
                (sel_c, picks_c, score_c),
                (sel_a, picks_a, score_a),
            ):
                keep = np.array([pos for pos, r_i in enumerate(elig_idx) if int(r_i) not in sel_set], dtype=np.int32)
                if keep.size > 0:
                    c_rows = elig_idx[keep]
                    order = np.lexsort((code_rank_all[c_rows], -sc_vec[keep]))
                    for r_i in c_rows[order[:CLOCK_BUDGET]]:
                        sel_set.add(int(r_i))
                        picks_list.append((int(r_i), k))
        else:
            n_pr = n_ub = n_uc = n_uc_ok = n_ms = 0
            empty = np.empty(0, dtype=np.float64)
            m_priced = evaluate_cross_section(empty, empty, empty, np.empty(0, dtype=np.int32))
            m_train = evaluate_cross_section(empty, empty, empty, np.empty(0, dtype=np.int32))

        cov = {
            "n_elig": n_e,
            "n_priced": n_pr,
            "n_unbought": n_ub,
            "n_unclosed": n_uc,
            "n_unclosed_markable": n_uc_ok,
            "n_missing": n_ms,
            "n_train_excluded": n_e - (n_pr + n_ub + n_uc_ok),
            "priced_coverage_rate": float(n_pr / n_e) if n_e > 0 else None,
            "train_mark_coverage_rate": float((n_pr + n_ub + n_uc_ok) / n_e) if n_e > 0 else None,
        }
        clocks_rec[f"c{k}"] = {
            "clock": k,
            "label": CLOCK_LABELS[k],
            "coverage": cov,
            "priced_only": {kk: _clean_nan(vv) for kk, vv in m_priced.items()},
            "train_mark": {kk: _clean_nan(vv) for kk, vv in m_train.items()},
        }

    # Accumulate v8 mature labels AFTER evaluation (strictly identical to v8)
    for k in range(N_CLOCKS):
        elig_idx, X, _ = clock_designs[k]
        ridge_state.add_day_clock(k, X, elig_idx, exec_arr)
    ridge_state.days_accumulated += 1

    # Daily equal-weight across the 5 clocks for both specs
    daily_specs: Dict[str, Dict[str, object]] = {}
    metric_keys = (
        "partial_spearman", "raw_spearman",
        "q5_minus_q1_gross_bp", "q5_gross_bp", "q1_gross_bp", "q5_pred_bp", "q1_pred_bp",
        "mean_pred_bp", "mean_real_bp", "mean_bias_bp", "abs_mean_bias_bp",
        "pred_std_bp", "real_std_bp",
        "mse_dm_zero_bp2", "mse_dm_model_bp2", "delta_mse_dm_bp2", "cs_r2_dm", "delta_mse_total_bp2",
    )
    for sp in SPEC_NAMES:
        d_blk: Dict[str, object] = {
            "n_eval_sum": int(sum(int(clocks_rec[f"c{k}"][sp]["n_eval"]) for k in range(N_CLOCKS))),
            "n_valid_clocks_partial": int(sum(int(clocks_rec[f"c{k}"][sp]["partial_valid"]) for k in range(N_CLOCKS))),
            "n_pred_degenerate_clocks": int(sum(int(clocks_rec[f"c{k}"][sp]["pred_degenerate"]) for k in range(N_CLOCKS))),
        }
        for mk in metric_keys:
            d_blk[mk] = _ew_mean([clocks_rec[f"c{k}"][sp][mk] for k in range(N_CLOCKS)])  # type: ignore[arg-type]
        daily_specs[sp] = d_blk

    # v8 buy-side parity block (Arm B gross-sorted, Arm C, Arm A)
    ev_b = _eval_picks(picks_b, exec_arr, TOP_BUDGET)
    ev_c = _eval_picks(picks_c, exec_arr, TOP_BUDGET)
    ev_a = _eval_picks(picks_a, exec_arr, TOP_BUDGET)
    v8_parity = {
        "arm_b_intents": ev_b["intents"],
        "arm_b_gross_bp_closed": ev_b["gross_bp_closed"],
        "arm_b_net_bp_closed": ev_b["net_bp_closed"],
        "arm_c_intents": ev_c["intents"],
        "arm_c_gross_bp_closed": ev_c["gross_bp_closed"],
        "arm_c_net_bp_closed": ev_c["net_bp_closed"],
        "arm_a_intents": ev_a["intents"],
        "arm_a_gross_bp_closed": ev_a["gross_bp_closed"],
        "arm_a_net_bp_closed": ev_a["net_bp_closed"],
    }

    return {
        "date": day,
        "fold": int(fold_id),
        "pool_stocks": int(n_stocks),
        "coverage": {
            "n_elig_sum": elig_sum,
            "n_priced_sum": priced_sum,
            "n_unbought_sum": unb_sum,
            "n_unclosed_sum": unc_sum,
            "n_unclosed_markable_sum": unc_mark_sum,
            "n_missing_sum": miss_sum,
            "n_train_excluded_sum": elig_sum - (priced_sum + unb_sum + unc_mark_sum),
            "priced_coverage_rate": float(priced_sum / elig_sum) if elig_sum > 0 else None,
            "train_mark_coverage_rate": float((priced_sum + unb_sum + unc_mark_sum) / elig_sum) if elig_sum > 0 else None,
        },
        "v8_parity": v8_parity,
        "daily_ew5": daily_specs,
        "clocks": clocks_rec,
    }


def flatten_clockresid_day(rec: Mapping[str, object]) -> Dict[str, object]:
    row: Dict[str, object] = {
        "date": rec["date"],
        "fold": rec["fold"],
        "pool_stocks": rec["pool_stocks"],
    }
    for k, v in rec["coverage"].items():  # type: ignore[union-attr]
        row[f"cov__{k}"] = v
    for k, v in rec["v8_parity"].items():  # type: ignore[union-attr]
        row[f"v8_parity__{k}"] = v
    for sp in SPEC_NAMES:
        for mk, mv in rec["daily_ew5"][sp].items():  # type: ignore[index]
            row[f"ew5__{sp}__{mk}"] = mv
    for k in range(N_CLOCKS):
        ck = rec["clocks"][f"c{k}"]  # type: ignore[index]
        for cf, cv in ck["coverage"].items():
            row[f"c{k}__cov__{cf}"] = cv
        for sp in SPEC_NAMES:
            for mk in (
                "n_eval", "pred_degenerate", "partial_valid",
                "partial_spearman", "raw_spearman",
                "q5_minus_q1_gross_bp", "q5_gross_bp", "q1_gross_bp", "q5_pred_bp", "q1_pred_bp",
                "mean_pred_bp", "mean_real_bp", "mean_bias_bp", "abs_mean_bias_bp",
                "mse_dm_zero_bp2", "mse_dm_model_bp2", "delta_mse_dm_bp2", "cs_r2_dm", "delta_mse_total_bp2",
            ):
                row[f"c{k}__{sp}__{mk}"] = ck[sp][mk]
    return row


def summarize_clockresid_slice(records: Sequence[Mapping[str, object]]) -> Dict[str, object]:
    n_days = len(records)

    def _arr(fn) -> np.ndarray:
        vals = [fn(r) for r in records]
        return np.array([np.nan if v is None else float(v) for v in vals], dtype=np.float64)

    hac_fields = (
        "partial_spearman", "raw_spearman",
        "q5_minus_q1_gross_bp", "q5_gross_bp", "q1_gross_bp", "q5_pred_bp", "q1_pred_bp",
        "mean_pred_bp", "mean_real_bp", "mean_bias_bp", "abs_mean_bias_bp",
        "pred_std_bp", "real_std_bp",
        "mse_dm_zero_bp2", "mse_dm_model_bp2", "delta_mse_dm_bp2", "cs_r2_dm", "delta_mse_total_bp2",
    )

    cov_tot = {
        "n_elig_sum": int(sum(int(r["coverage"]["n_elig_sum"]) for r in records)),
        "n_priced_sum": int(sum(int(r["coverage"]["n_priced_sum"]) for r in records)),
        "n_unbought_sum": int(sum(int(r["coverage"]["n_unbought_sum"]) for r in records)),
        "n_unclosed_sum": int(sum(int(r["coverage"]["n_unclosed_sum"]) for r in records)),
        "n_unclosed_markable_sum": int(sum(int(r["coverage"]["n_unclosed_markable_sum"]) for r in records)),
        "n_missing_sum": int(sum(int(r["coverage"]["n_missing_sum"]) for r in records)),
        "n_train_excluded_sum": int(sum(int(r["coverage"]["n_train_excluded_sum"]) for r in records)),
    }
    cov_tot["priced_coverage_rate"] = (
        float(cov_tot["n_priced_sum"] / cov_tot["n_elig_sum"]) if cov_tot["n_elig_sum"] > 0 else None
    )
    cov_tot["train_mark_coverage_rate"] = (
        float((cov_tot["n_priced_sum"] + cov_tot["n_unbought_sum"] + cov_tot["n_unclosed_markable_sum"]) / cov_tot["n_elig_sum"])
        if cov_tot["n_elig_sum"] > 0 else None
    )

    ew5_summary: Dict[str, Dict[str, object]] = {}
    for sp in SPEC_NAMES:
        h_blk = {f: newey_west_hac(_arr(lambda r, s=sp, fld=f: r["daily_ew5"][s][fld]), hac_lag=5) for f in hac_fields}
        m0 = _arr(lambda r, s=sp: r["daily_ew5"][s]["mse_dm_zero_bp2"])
        mm = _arr(lambda r, s=sp: r["daily_ew5"][s]["mse_dm_model_bp2"])
        fin = np.isfinite(m0) & np.isfinite(mm)
        agg_r2 = float(1.0 - mm[fin].sum() / m0[fin].sum()) if (fin.any() and m0[fin].sum() > 0) else None
        ew5_summary[sp] = {
            "n_eval_total": int(sum(int(r["daily_ew5"][sp]["n_eval_sum"]) for r in records)),
            "n_clock_days_partial_valid": int(sum(int(r["daily_ew5"][sp]["n_valid_clocks_partial"]) for r in records)),
            "n_clock_days_pred_degenerate": int(sum(int(r["daily_ew5"][sp]["n_pred_degenerate_clocks"]) for r in records)),
            "agg_cs_r2_dm": agg_r2,
            "hac5": h_blk,
        }

    clocks_summary: Dict[str, Dict[str, object]] = {}
    for k in range(N_CLOCKS):
        ck = f"c{k}"
        c_cov = {
            "n_elig_total": int(sum(int(r["clocks"][ck]["coverage"]["n_elig"]) for r in records)),
            "n_priced_total": int(sum(int(r["clocks"][ck]["coverage"]["n_priced"]) for r in records)),
            "n_unbought_total": int(sum(int(r["clocks"][ck]["coverage"]["n_unbought"]) for r in records)),
            "n_unclosed_total": int(sum(int(r["clocks"][ck]["coverage"]["n_unclosed"]) for r in records)),
            "n_unclosed_markable_total": int(sum(int(r["clocks"][ck]["coverage"]["n_unclosed_markable"]) for r in records)),
            "n_missing_total": int(sum(int(r["clocks"][ck]["coverage"]["n_missing"]) for r in records)),
            "n_train_excluded_total": int(sum(int(r["clocks"][ck]["coverage"]["n_train_excluded"]) for r in records)),
            "mean_n_elig": float(np.mean([int(r["clocks"][ck]["coverage"]["n_elig"]) for r in records])) if n_days else None,
            "min_n_elig": int(min(int(r["clocks"][ck]["coverage"]["n_elig"]) for r in records)) if n_days else None,
            "mean_n_priced": float(np.mean([int(r["clocks"][ck]["coverage"]["n_priced"]) for r in records])) if n_days else None,
            "min_n_priced": int(min(int(r["clocks"][ck]["coverage"]["n_priced"]) for r in records)) if n_days else None,
        }
        c_cov["priced_coverage_rate"] = (
            float(c_cov["n_priced_total"] / c_cov["n_elig_total"]) if c_cov["n_elig_total"] > 0 else None
        )
        c_cov["train_mark_coverage_rate"] = (
            float((c_cov["n_priced_total"] + c_cov["n_unbought_total"] + c_cov["n_unclosed_markable_total"]) / c_cov["n_elig_total"])
            if c_cov["n_elig_total"] > 0 else None
        )

        sp_blks = {}
        for sp in SPEC_NAMES:
            h_blk = {f: newey_west_hac(_arr(lambda r, c=ck, s=sp, fld=f: r["clocks"][c][s][fld]), hac_lag=5) for f in hac_fields}
            m0 = _arr(lambda r, c=ck, s=sp: r["clocks"][c][s]["mse_dm_zero_bp2"])
            mm = _arr(lambda r, c=ck, s=sp: r["clocks"][c][s]["mse_dm_model_bp2"])
            fin = np.isfinite(m0) & np.isfinite(mm)
            agg_r2 = float(1.0 - mm[fin].sum() / m0[fin].sum()) if (fin.any() and m0[fin].sum() > 0) else None
            sp_blks[sp] = {
                "n_eval_total": int(sum(int(r["clocks"][ck][sp]["n_eval"]) for r in records)),
                "n_valid_days_partial": int(sum(int(r["clocks"][ck][sp]["partial_valid"]) for r in records)),
                "n_pred_degenerate_days": int(sum(int(r["clocks"][ck][sp]["pred_degenerate"]) for r in records)),
                "agg_cs_r2_dm": agg_r2,
                "hac5": h_blk,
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
        "daily_ew5": ew5_summary,
        "clocks": clocks_summary,
    }
