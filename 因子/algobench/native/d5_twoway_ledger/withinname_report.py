"""[withinname] v28: Strictly read-only two-way WLS-FWL (Cell FE D vs Cell+Stock FE D+S) decomposition
of the v27 aux2 (R vs nonR) differential on SHA-verified A3 four-scale tail matched cells.

Tests whether the broad R vs nonR differential in A3 2%-5% tail slots is explained by time-invariant
stock characteristics (stock FE S) or by within-stock state switching (R=0 <-> R=1):
  - Sample locked to v27 aux2 matched cells c=(day, rank_band, pre_tick_cost_layer) with Q_L>0 & Q_R>0;
    all positive-request records retained (unfilled positive requests have y=0, never filtered).
  - Weights w_i = q_i * M_c / Q_side(c) / prev_nav_t; outcome y_i = open_date_lot_pnl / q_i * 1e4.
    Exact daily bridge verified: sum(signed w_i * y_i) == v27 aux2 diff bp; m_t = sum_{c on t} M_c / prev_nav_t.
  - Primary cost level: T0 +1 tick/leg (physical shares); secondary: 0-tick.
  - Independently re-estimated from scratch on each window: ready_268 (days 40..307), first_ready_114 (40..153),
    and second_154 (154..307) — NEVER using full-period stock FE to explain sub-windows.
  - Weighted FWL Schur-complement PCG solver for (D + S) with verified cell & stock moment orthogonality (<1e-11),
    explicit connected-component & switcher diagnostics, and strict unidentification guard (NEVER silently 0).
  - Daily-clustered Newey-West HAC5 (Bartlett lag=min(5,T-1), including empty days with score 0) for beta_D,
    beta_DS, and paired same-day influence difference (beta_DS - beta_D).
  - Zero SQL, zero re-simulation, zero tuning, zero security IDs exported; compact lossless-gzip receipts <= 2.0 MiB.
"""
from collections import defaultdict, deque
import csv
import json
import math
from pathlib import Path
from statistics import fmean
import sys

from headcash_report import EXPECTED_CASHBRIDGE_SHAS, verify_sha_map
from priorreach_report import compute_rank_pool_sizes, rank_band_cuts
from recenthead_report import assign_pit_40d_head_history, recenthead_slices
from replacebase_grid import ALL_SCALES, MISSING_A2_SCALES
from replacebase_report import (
    EXPECTED_EXITCAPACITY_SHAS,
    audit_alias_accounts,
    load_alias_accounts,
)
from restorescale_report import write_lossless_gzip
from tailcost_report import V2TailSlot, assign_day_cost_layers
from tickstress_report import read_projection_factors_and_limits
from verify import read, require

Z95 = 1.959963984540054


def residualize_cell_only(values, cell_ids, weights, n_cells):
    """Exact weighted projection onto orthogonal complement of cell FE D."""
    w_sum = [0.0] * n_cells
    wz_sum = [0.0] * n_cells
    for v, c, w in zip(values, cell_ids, weights):
        w_sum[c] += w
        wz_sum[c] += w * v
    means = [wz_sum[c] / w_sum[c] if w_sum[c] > 0.0 else 0.0 for c in range(n_cells)]
    res = [v - means[c] for v, c in zip(values, cell_ids)]
    max_mom = 0.0
    chk = [0.0] * n_cells
    for r, c, w in zip(res, cell_ids, weights):
        chk[c] += w * r
    for c in range(n_cells):
        if w_sum[c] > 0.0:
            max_mom = max(max_mom, abs(chk[c]) / w_sum[c])
    return res, max_mom


def solve_weighted_twoway_fwl(values, cell_ids, stock_ids, weights, n_cells, n_stocks, *, tol=1e-13, max_iter=2000):
    """Exact weighted FWL residualization z_tilde = (I - P_{D+S}) z via Schur-complement PCG.

    Solves (A * gamma)_s = W_s * gamma_s - sum_{i in s} w_i * [sum_{j in c(i)} w_j * gamma_{s(j)}] / W_{c(i)}
                         = sum_{i in s} w_i * (z_i - z_bar_{c(i)}) = b_s
    where A is symmetric positive semidefinite (handles disconnected bipartite graphs cleanly!).
    Returns (z_tilde, info_dict) with exact verified cell & stock weighted moment errors.
    """
    n_obs = len(values)
    if n_obs == 0:
        return [], {"iters": 0, "converged": True, "max_cell_moment_err": 0.0, "max_stock_moment_err": 0.0, "rel_res": 0.0}

    w_cell = [0.0] * n_cells
    w_stock = [0.0] * n_stocks
    wz_cell = [0.0] * n_cells
    for v, c, s, w in zip(values, cell_ids, stock_ids, weights):
        w_cell[c] += w
        w_stock[s] += w
        wz_cell[c] += w * v

    # Build RHS b_s = sum_{i in s} w_i * (z_i - z_bar_c)
    z_bar_c = [wz_cell[c] / w_cell[c] if w_cell[c] > 0.0 else 0.0 for c in range(n_cells)]
    b = [0.0] * n_stocks
    # Exact diagonal of Schur matrix A: diag_s = W_s - sum_{i in s} w_i^2 / W_{c(i)}
    # (note: if a stock appears only once in a cell, sum_{i in c, s(i)=s} w_i^2; exact diagonal sums (sum_{i in c & s} w_i)^2 / W_c)
    cs_w = defaultdict(float)
    for c, s, w in zip(cell_ids, stock_ids, weights):
        cs_w[(c, s)] += w
    diag_a = list(w_stock)
    for (c, s), wcs in cs_w.items():
        if w_cell[c] > 0.0:
            diag_a[s] -= (wcs * wcs) / w_cell[c]
    inv_m = [(1.0 / d if d > 1e-18 * max(w_stock[s], 1.0) else (1.0 / w_stock[s] if w_stock[s] > 0.0 else 0.0)) for s, d in enumerate(diag_a)]

    for v, c, s, w in zip(values, cell_ids, stock_ids, weights):
        b[s] += w * (v - z_bar_c[c])

    b_norm = math.sqrt(sum(x * x for x in b))

    def _matvec(g):
        # Compute cell means of g: gc[c] = sum_{i in c} w_i * g[s(i)] / W_c
        gc = [0.0] * n_cells
        for c, s, w in zip(cell_ids, stock_ids, weights):
            gc[c] += w * g[s]
        for c in range(n_cells):
            if w_cell[c] > 0.0:
                gc[c] /= w_cell[c]
        out = [w_stock[s] * g[s] for s in range(n_stocks)]
        for c, s, w in zip(cell_ids, stock_ids, weights):
            out[s] -= w * gc[c]
        return out

    gamma = [0.0] * n_stocks
    iters = 0
    converged = True
    rel_res = 0.0
    if b_norm > 0.0:
        r = list(b)
        z = [inv_m[s] * r[s] for s in range(n_stocks)]
        p = list(z)
        rz = sum(r[s] * z[s] for s in range(n_stocks))
        converged = False
        for it in range(1, max_iter + 1):
            iters = it
            ap = _matvec(p)
            pap = sum(p[s] * ap[s] for s in range(n_stocks))
            if pap <= 0.0:
                break
            alpha = rz / pap
            for s in range(n_stocks):
                gamma[s] += alpha * p[s]
                r[s] -= alpha * ap[s]
            r_norm = math.sqrt(sum(x * x for x in r))
            rel_res = r_norm / b_norm
            if rel_res <= tol:
                converged = True
                break
            z = [inv_m[s] * r[s] for s in range(n_stocks)]
            rz_new = sum(r[s] * z[s] for s in range(n_stocks))
            if rz <= 0.0:
                break
            beta_cg = rz_new / rz
            for s in range(n_stocks):
                p[s] = z[s] + beta_cg * p[s]
            rz = rz_new

    # Recover alpha_c = sum_{i in c} w_i * (v_i - gamma_{s(i)}) / W_c, then z_tilde = v_i - alpha_c - gamma_s
    num_c = [0.0] * n_cells
    for v, c, s, w in zip(values, cell_ids, stock_ids, weights):
        num_c[c] += w * (v - gamma[s])
    alpha_c = [num_c[c] / w_cell[c] if w_cell[c] > 0.0 else 0.0 for c in range(n_cells)]
    z_tilde = [v - alpha_c[c] - gamma[s] for v, c, s in zip(values, cell_ids, stock_ids)]

    # Independently verify weighted orthogonality moments on EVERY cell and EVERY stock
    chk_c = [0.0] * n_cells
    chk_s = [0.0] * n_stocks
    for zt, c, s, w in zip(z_tilde, cell_ids, stock_ids, weights):
        wz = w * zt
        chk_c[c] += wz
        chk_s[s] += wz
    max_c_err = max((abs(chk_c[c]) / w_cell[c] for c in range(n_cells) if w_cell[c] > 0.0), default=0.0)
    max_s_err = max((abs(chk_s[s]) / w_stock[s] for s in range(n_stocks) if w_stock[s] > 0.0), default=0.0)
    v_scale = max((abs(v) for v in values), default=1.0)
    if v_scale <= 0.0:
        v_scale = 1.0
    require(
        converged and max_c_err <= 1e-9 * v_scale + 1e-11 and max_s_err <= 1e-9 * v_scale + 1e-11,
        f"FWL PCG convergence/moment failure: conv={converged} it={iters} rel={rel_res} c_err={max_c_err} s_err={max_s_err}",
    )
    return z_tilde, {
        "iters": iters,
        "converged": converged,
        "rel_res": rel_res,
        "max_cell_moment_err": max_c_err,
        "max_stock_moment_err": max_s_err,
    }


def hac5_sum_var(daily_series):
    """Newey-West HAC5 variance of sum_{t=0}^{T-1} daily_series[t] (Bartlett kernel, L=min(5,T-1), mean-zero score)."""
    t_len = len(daily_series)
    if t_len == 0:
        return 0.0
    v = sum(x * x for x in daily_series)
    max_lag = min(5, t_len - 1)
    for k in range(1, max_lag + 1):
        w = 1.0 - k / (max_lag + 1.0)
        cov = sum(daily_series[i] * daily_series[i - k] for i in range(k, t_len))
        v += 2.0 * w * cov
    return max(v, 0.0)


def compute_bipartite_and_switcher_diagnostics(obs, n_cells, n_stocks):
    """Analyze stock single-sidedness, R-state switching, and bipartite (cell, stock) connected components."""
    stock_r = defaultdict(set)
    stock_w = [0.0] * n_stocks
    adj_c = [[] for _ in range(n_cells)]
    adj_s = [[] for _ in range(n_stocks)]
    tot_w = 0.0
    for ob in obs:
        c, s, r, w = ob["cid"], ob["sid"], ob["R"], ob["w"]
        stock_r[s].add(r)
        stock_w[s] += w
        tot_w += w
        adj_c[c].append(s)
        adj_s[s].append(c)

    only_r1 = only_r0 = switchers = 0
    w_r1 = w_r0 = w_sw = 0.0
    for s in range(n_stocks):
        rs = stock_r[s]
        if rs == {1}:
            only_r1 += 1
            w_r1 += stock_w[s]
        elif rs == {0}:
            only_r0 += 1
            w_r0 += stock_w[s]
        elif len(rs) == 2:
            switchers += 1
            w_sw += stock_w[s]

    # Connected components of bipartite (cell, stock) graph via BFS
    vis_c = [False] * n_cells
    vis_s = [False] * n_stocks
    n_comp = 0
    comp_with_switcher = 0
    for c0 in range(n_cells):
        if vis_c[c0]:
            continue
        n_comp += 1
        q = deque([("c", c0)])
        vis_c[c0] = True
        has_sw = False
        while q:
            typ, u = q.popleft()
            if typ == "c":
                for s in adj_c[u]:
                    if not vis_s[s]:
                        vis_s[s] = True
                        if len(stock_r[s]) == 2:
                            has_sw = True
                        q.append(("s", s))
            else:
                for c in adj_s[u]:
                    if not vis_c[c]:
                        vis_c[c] = True
                        q.append(("c", c))
        if has_sw:
            comp_with_switcher += 1

    return {
        "n_obs": len(obs),
        "n_cells": n_cells,
        "n_stocks_total": n_stocks,
        "n_stocks_only_R1": only_r1,
        "n_stocks_only_R0": only_r0,
        "n_stocks_single_side": only_r1 + only_r0,
        "n_stocks_switchers": switchers,
        "weight_total": tot_w,
        "weight_only_R1": w_r1,
        "weight_only_R0": w_r0,
        "weight_single_side": w_r1 + w_r0,
        "weight_switchers": w_sw,
        "weight_share_single_side": ((w_r1 + w_r0) / tot_w) if tot_w > 0.0 else None,
        "weight_share_switchers": (w_sw / tot_w) if tot_w > 0.0 else None,
        "n_connected_components": n_comp,
        "n_components_with_switcher_stock": comp_with_switcher,
    }


def estimate_window_wls_fwl(obs_in_window, n_days_window, m_by_day):
    """Independently estimate WLS Cell-FE (D) and Cell+Stock-FE (D+S) on one evaluation window.

    Args:
      obs_in_window: list of dicts with {local_day (0..n_days_window-1), cell_key, stock_key, R (0/1), w (>0), y_1t, y_0t}
      n_days_window: total trading days in window (including empty days!)
      m_by_day: list of length n_days_window giving m_t = sum_{c on t} M_c / prev_nav_t (0.0 on empty days)

    Returns (summary_dict, daily_arrays_dict).
    """
    require(len(m_by_day) == n_days_window, "m_by_day length mismatch")
    m_mean = fmean(m_by_day) if n_days_window > 0 else 0.0

    # Re-index cells and stocks strictly within this window (never leak other windows!)
    cell_map, stock_map = {}, {}
    obs = []
    for o in obs_in_window:
        ck, sk = o["cell_key"], o["stock_key"]
        if ck not in cell_map:
            cell_map[ck] = len(cell_map)
        if sk not in stock_map:
            stock_map[sk] = len(stock_map)
        obs.append({
            "t": o["local_day"],
            "cid": cell_map[ck],
            "sid": stock_map[sk],
            "R": float(o["R"]),
            "w": float(o["w"]),
            "y_1t": float(o["y_1t"]),
            "y_0t": float(o["y_0t"]),
        })

    n_cells = len(cell_map)
    n_stocks = len(stock_map)
    cids = [o["cid"] for o in obs]
    sids = [o["sid"] for o in obs]
    ws = [o["w"] for o in obs]
    rs = [o["R"] for o in obs]
    ts = [o["t"] for o in obs]

    diag = compute_bipartite_and_switcher_diagnostics(obs, n_cells, n_stocks)
    diag["n_days_total"] = n_days_window
    diag["n_days_active"] = sum(1 for x in m_by_day if x > 0.0)
    diag["m_mean"] = m_mean
    diag["m_sum"] = sum(m_by_day)

    # Residualize R under D and under D+S
    r_d, r_d_c_err = residualize_cell_only(rs, cids, ws, n_cells)
    r_ds, r_ds_info = solve_weighted_twoway_fwl(rs, cids, sids, ws, n_cells, n_stocks)

    xx_d_day = [0.0] * n_days_window
    xx_ds_day = [0.0] * n_days_window
    for t, w, rd, rds in zip(ts, ws, r_d, r_ds):
        xx_d_day[t] += w * rd * rd
        xx_ds_day[t] += w * rds * rds

    denom_d = sum(xx_d_day)
    denom_ds = sum(xx_ds_day)
    # By weighted Pythagoras, denom_ds <= denom_d + eps
    require(denom_ds <= denom_d + 1e-10 * max(denom_d, 1.0), f"Pythagoras violated: ds={denom_ds} > d={denom_d}")
    eff_var_ratio = (denom_ds / denom_d) if denom_d > 0.0 else None

    id_d = denom_d > 1e-15
    id_ds = id_d and (denom_ds > 1e-12 * denom_d)

    daily_out = {
        "xx_D": xx_d_day,
        "xx_DS": xx_ds_day,
    }
    by_cost = {}

    for cost_key, y_field in (("1t", "y_1t"), ("0t", "y_0t")):
        ys = [o[y_field] for o in obs]
        y_d, y_d_c_err = residualize_cell_only(ys, cids, ws, n_cells)
        y_ds, y_ds_info = solve_weighted_twoway_fwl(ys, cids, sids, ws, n_cells, n_stocks)

        xy_d_day = [0.0] * n_days_window
        xy_ds_day = [0.0] * n_days_window
        for t, w, rd, rds, yd, yds in zip(ts, ws, r_d, r_ds, y_d, y_ds):
            xy_d_day[t] += w * rd * yd
            xy_ds_day[t] += w * rds * yds

        def _fit_one(identified, denom, xx_day, xy_day, status_if_unid):
            if not identified:
                return {
                    "identified": False,
                    "status": status_if_unid,
                    "beta_bp_per_req": None,
                    "se_hac5": None,
                    "t_hac5": None,
                    "hac95": None,
                    "implied_account_bp_beta_times_m_mean": None,
                    "denom_xx": denom,
                }, [0.0] * n_days_window, None
            beta = sum(xy_day) / denom
            g_day = [xy_day[t] - beta * xx_day[t] for t in range(n_days_window)]
            require(abs(sum(g_day)) < 1e-7 * max(abs(sum(xy_day)), 1.0), f"score sum nonzero {sum(g_day)}")
            psi_day = [g_day[t] / denom for t in range(n_days_window)]
            var_b = hac5_sum_var(psi_day)
            se = math.sqrt(var_b)
            t_stat = (beta / se) if se > 0.0 else None
            ci = [beta - Z95 * se, beta + Z95 * se] if se is not None else None
            return {
                "identified": True,
                "status": "identified",
                "beta_bp_per_req": beta,
                "se_hac5": se,
                "t_hac5": t_stat,
                "hac95": ci,
                "implied_account_bp_beta_times_m_mean": beta * m_mean,
                "denom_xx": denom,
            }, g_day, psi_day

        fit_d, g_d_day, psi_d = _fit_one(id_d, denom_d, xx_d_day, xy_d_day, "unidentified_zero_D_denom")
        fit_ds, g_ds_day, psi_ds = _fit_one(id_ds, denom_ds, xx_ds_day, xy_ds_day, "unidentified_collinear_R_with_D_and_S")
        fit_d["max_cell_moment_err"] = max(r_d_c_err, y_d_c_err)
        fit_ds["solver_r"] = r_ds_info
        fit_ds["solver_y"] = y_ds_info

        if id_d and id_ds:
            diff_beta = fit_ds["beta_bp_per_req"] - fit_d["beta_bp_per_req"]
            dpsi = [psi_ds[t] - psi_d[t] for t in range(n_days_window)]
            se_diff = math.sqrt(hac5_sum_var(dpsi))
            t_diff = (diff_beta / se_diff) if se_diff > 0.0 else None
            ci_diff = [diff_beta - Z95 * se_diff, diff_beta + Z95 * se_diff]
            b_d = fit_d["beta_bp_per_req"]
            paired = {
                "identified": True,
                "diff_DS_minus_D_bp_per_req": diff_beta,
                "diff_D_minus_DS_bp_per_req": -diff_beta,
                "se_hac5": se_diff,
                "t_hac5_DS_minus_D": t_diff,
                "hac95_DS_minus_D": ci_diff,
                "diff_implied_account_bp": diff_beta * m_mean,
                "retention_ratio_DS_over_D": (fit_ds["beta_bp_per_req"] / b_d) if abs(b_d) > 1e-12 else None,
            }
        else:
            paired = {
                "identified": False,
                "status": "unidentified_cannot_compare",
                "diff_DS_minus_D_bp_per_req": None,
                "diff_D_minus_DS_bp_per_req": None,
                "se_hac5": None,
                "t_hac5_DS_minus_D": None,
                "hac95_DS_minus_D": None,
                "diff_implied_account_bp": None,
                "retention_ratio_DS_over_D": None,
            }

        daily_out[f"xy_D_{cost_key}"] = xy_d_day
        daily_out[f"g_D_{cost_key}"] = g_d_day
        daily_out[f"xy_DS_{cost_key}"] = xy_ds_day
        daily_out[f"g_DS_{cost_key}"] = g_ds_day
        by_cost[cost_key] = {
            "D_only": fit_d,
            "D_plus_S": fit_ds,
            "paired_diff": paired,
        }

    summary = {
        "diagnostics": {
            **diag,
            "denom_D": denom_d,
            "denom_DS": denom_ds,
            "eff_var_ratio_DS_over_D": eff_var_ratio,
            "D_identified": id_d,
            "DS_identified": id_ds,
        },
        "primary_T0_plus_1tick": by_cost["1t"],
        "secondary_0tick": by_cost["0t"],
    }
    return summary, daily_out


def build_matched_obs_for_scale(n, dates, tslots, hist_assign, cost_layers, prev_navs):
    """Extract locked v27 aux2 (R vs nonR within cell=(day,rank_band,cost_layer)) positive-request obs & weights.

    Also verifies daily sum(signed w_i * y_i) == exact v27 aux2 diff bp on EVERY day!
    """
    obs_by_day = [[] for _ in range(n)]
    m_by_day = [0.0] * n
    v27_diff_0t = [0.0] * n
    v27_diff_1t = [0.0] * n
    max_bridge_err_bp = 0.0

    for t in range(n):
        pnav = prev_navs[t]
        day_s = tslots[t]
        hmap = hist_assign[t]
        cmap = cost_layers[t]

        cells = defaultdict(lambda: {1: [], 0: []})
        for s in day_s:
            if s.is_zero_req:
                continue
            cl = cmap[s.panel_id]
            if cl not in ("low", "high"):
                continue
            r_flag = hmap[s.panel_id]["R"]
            cells[(t, s.rank_band, cl)][r_flag].append(s)

        signed_0 = signed_1 = 0.0
        ref_0 = ref_1 = 0.0
        for cell_key, sides in cells.items():
            ls, rs = sides[1], sides[0]
            ql = sum(s.req_yuan for s in ls)
            qr = sum(s.req_yuan for s in rs)
            if ql <= 0.0 or qr <= 0.0:
                continue
            m_c = min(ql, qr)
            m_by_day[t] += m_c / pnav

            # Independent v27 aux2 cell calculation
            ref_0 += (sum(s.net_pnl_0_yuan for s in ls) * (m_c / ql) - sum(s.net_pnl_0_yuan for s in rs) * (m_c / qr)) * 1e4 / pnav
            ref_1 += (sum(s.net_pnl_1t_yuan for s in ls) * (m_c / ql) - sum(s.net_pnl_1t_yuan for s in rs) * (m_c / qr)) * 1e4 / pnav

            for r_flag, side_slots, q_side in ((1, ls, ql), (0, rs, qr)):
                sgn = 1.0 if r_flag == 1 else -1.0
                for s in side_slots:
                    q_i = s.req_yuan
                    require(q_i > 0.0, "non-positive req in matched cell")
                    w_i = (q_i * m_c / q_side) / pnav
                    y_0 = (s.net_pnl_0_yuan / q_i) * 1e4
                    y_1 = (s.net_pnl_1t_yuan / q_i) * 1e4
                    signed_0 += sgn * w_i * y_0
                    signed_1 += sgn * w_i * y_1
                    obs_by_day[t].append({
                        "day_idx": t,
                        "cell_key": cell_key,
                        "stock_key": s.panel_id,
                        "R": r_flag,
                        "w": w_i,
                        "y_0t": y_0,
                        "y_1t": y_1,
                    })

        v27_diff_0t[t] = ref_0
        v27_diff_1t[t] = ref_1
        max_bridge_err_bp = max(max_bridge_err_bp, abs(signed_0 - ref_0), abs(signed_1 - ref_1))

    require(max_bridge_err_bp < 1e-10, f"v27 aux2 daily bridge error {max_bridge_err_bp}")
    return obs_by_day, m_by_day, v27_diff_0t, v27_diff_1t, max_bridge_err_bp


def build_report(work_ro, cb_root, ec_root, mode, out_json, out_csv=None):
    # 1. Verify ALL reused full ledgers byte-for-byte via SHA-256
    cb_shas = verify_sha_map(cb_root, EXPECTED_CASHBRIDGE_SHAS["full"], "cashbridge_v8_full")
    ec_shas = verify_sha_map(ec_root, EXPECTED_EXITCAPACITY_SHAS["full"], "exitcapacity_v12_full")

    # 2. Load A3 across all 4 scales + 100M A3 parity check
    cb_specs = [("A3_100m", "priority2_5_c3", 100_000_000)]
    ec_specs = (
        [(f"A3_{tag}", "priority2_5_am_c3", cap) for tag, cap in MISSING_A2_SCALES]
        + [("EC_A3_100m_CHK", "priority2_5_am_c3", 100_000_000)]
    )
    accounts = {}
    accounts.update(load_alias_accounts(cb_root, cb_specs))
    accounts.update(load_alias_accounts(ec_root, ec_specs))

    full_dates = [r["date"] for r in accounts["A3_100m"]]
    require(len(full_dates) == 308 and max(full_dates) <= "2025-09-30", f"invalid calendar {len(full_dates)}")
    for al, arr in accounts.items():
        require([r["date"] for r in arr] == full_dates, f"date align {al}")

    max_100m_ec_cb_err = max(
        max(abs(rc["nav"] - re_["nav"]), abs(rc["ex_bp"] - re_["ex_bp"]))
        for rc, re_ in zip(accounts["A3_100m"], accounts["EC_A3_100m_CHK"], strict=True)
    )
    require(max_100m_ec_cb_err < 1e-9, f"100M A3 parity err {max_100m_ec_cb_err}")

    # 3. Single-pass projection read + full physical-share FIFO lot audit
    n_sz = len((work_ro / "codes.txt").read_text(encoding="utf-8").split())
    factors_list, refs_list, lim_dn_list, lim_up_list, _rets = read_projection_factors_and_limits(work_ro, full_dates, n_sz)
    proj_by_date = {d: (factors_list[i], lim_up_list[i], lim_dn_list[i]) for i, d in enumerate(full_dates)}

    audits, lot_summaries, stock_maps = {}, {}, {}
    for label, root, sp in (
        ("reused_v8_cashbridge_A3_100m", cb_root, cb_specs),
        ("reused_v12_exitcapacity_A3_20_30_50m", ec_root, ec_specs[:3]),
    ):
        au, ls, sm = audit_alias_accounts(root, sp, accounts, proj_by_date)
        audits[label] = au
        lot_summaries.update(ls)
        stock_maps.update(sm)

    total_anom = sum(a["price_anomalies"] for a in audits.values())
    total_unattr = sum(a["unattributable_events"] for a in audits.values())
    require(total_anom == 0 and total_unattr == 0, "price anomalies or unattributable events")
    for tag, _ in ALL_SCALES:
        require(lot_summaries[f"A3_{tag}"]["terminal_unclosed_lots"] == 0, f"unclosed lots A3_{tag}")

    n = 64 if mode == "pilot64" else 308
    dates = full_dates[:n]
    date_to_idx = {d: i for i, d in enumerate(dates)}
    pool_sizes = compute_rank_pool_sizes(work_ro, dates)

    # 4. Build V2TailSlot arrays + canonical top-2% head roster (identical to v27)
    tail_lot_lookup = {}
    for tag, _ in ALL_SCALES:
        al = f"A3_{tag}"
        for lot in stock_maps[al]["tail"]["lots"]:
            if lot["open_date"] not in date_to_idx:
                continue
            k_lot = (al, lot["open_date"], lot["pid"])
            require(k_lot not in tail_lot_lookup, f"duplicate tail lot {k_lot}")
            tail_lot_lookup[k_lot] = lot

    head_roster_by_scale = {tag: [set() for _ in range(n)] for tag, _ in ALL_SCALES}
    tail_slots_by_scale = {tag: [[] for _ in range(n)] for tag, _ in ALL_SCALES}

    for root, sp in ((cb_root, cb_specs), (ec_root, ec_specs[:3])):
        pair_to_tag = {(raw_arm, cap): al.split("_", 1)[1] for al, raw_arm, cap in sp}
        for o in read(root / "daily.csv.orders.csv"):
            if int(o["kind"]) != 3:
                continue
            t = date_to_idx.get(o["date"])
            if t is None:
                continue
            tag = pair_to_tag.get((o["arm"], int(float(o["capital"]))))
            if tag is None:
                continue
            al = f"A3_{tag}"
            pid = int(o["id"])
            if int(o["head"]) == 1:
                head_roster_by_scale[tag][t].add(pid)
            else:
                k2, k3, k4, k5 = rank_band_cuts(pool_sizes[t])
                j = k2 + len(tail_slots_by_scale[tag][t])
                band = "2-3%" if j < k3 else ("3-4%" if j < k4 else "4-5%")
                filled = float(o["filled"])
                lot = tail_lot_lookup.get((al, o["date"], pid))
                require((lot is not None) == (filled > 0.0), f"lot/filled mismatch {al} {o['date']} {pid}")
                tail_slots_by_scale[tag][t].append(V2TailSlot(
                    day_idx=t, date=o["date"], panel_id=pid, rank_band=band,
                    prev_nav=accounts[al][t]["prev_nav"],
                    raw_req_shares=float(o["raw"]), req_yuan=float(o["reserved"]),
                    limit_yuan=float(o["limit"]), ref_price_yuan=refs_list[t].get(pid, math.nan),
                    filled_shares=filled,
                    entry_yuan_ex_fee=lot["entry_yuan"] if lot is not None else 0.0,
                    net_pnl_0_yuan=(lot["entry_flow"] + lot["exit_flow"]) if lot is not None else 0.0,
                    tick1_fee_yuan=lot["tick1_fee_yuan"] if lot is not None else 0.0,
                    bp1_fee_yuan=lot["bp1_fee_yuan"] if lot is not None else 0.0,
                    carried=bool(lot["carried"]) if lot is not None else False,
                ))

    canonical_head_roster = head_roster_by_scale["100m"]
    for t in range(n):
        for tag, _ in ALL_SCALES:
            require(head_roster_by_scale[tag][t] == canonical_head_roster[t], f"head roster diff {tag} day {t}")

    # 5. Estimate D and D+S INDEPENDENTLY on each window across all 4 scales
    slices = recenthead_slices(n, mode)
    target_windows = ("pilot_eval_24",) if mode == "pilot64" else ("ready_268", "first_ready_114", "second_154")

    scales_out = {}
    csv_store = {}

    for tag, cap in ALL_SCALES:
        al = f"A3_{tag}"
        tslots = tail_slots_by_scale[tag]
        prev_navs = [accounts[al][t]["prev_nav"] for t in range(n)]
        hist_assign = assign_pit_40d_head_history(n, canonical_head_roster, tslots, recent_win=20, distant_win=20)
        cost_layers = [assign_day_cost_layers(tslots[t])[1] for t in range(n)]

        obs_by_day, m_by_day, v27_0t, v27_1t, max_br_err = build_matched_obs_for_scale(
            n, dates, tslots, hist_assign, cost_layers, prev_navs,
        )

        win_out = {}
        win_daily = {}
        for wk in target_windows:
            mask = slices[wk]
            idxs = [i for i, ok in enumerate(mask) if ok]
            g2l = {g_i: l_i for l_i, g_i in enumerate(idxs)}
            w_obs = []
            for g_i in idxs:
                l_i = g2l[g_i]
                for o in obs_by_day[g_i]:
                    w_obs.append({**o, "local_day": l_i})
            w_m = [m_by_day[g_i] for g_i in idxs]
            res_w, d_w = estimate_window_wls_fwl(w_obs, len(idxs), w_m)

            # Verify D_only implied_account_bp == mean(v27 aux2 diff bp) identically on EVERY window & BOTH cost levels!
            ref_m_1t = fmean(v27_1t[g_i] for g_i in idxs)
            ref_m_0t = fmean(v27_0t[g_i] for g_i in idxs)
            imp_1t = res_w["primary_T0_plus_1tick"]["D_only"]["implied_account_bp_beta_times_m_mean"]
            imp_0t = res_w["secondary_0tick"]["D_only"]["implied_account_bp_beta_times_m_mean"]
            err_1t = abs(imp_1t - ref_m_1t)
            err_0t = abs(imp_0t - ref_m_0t)
            require(err_1t < 1e-10 and err_0t < 1e-10, f"D_only v27 restoration failed {tag} {wk}: {err_1t} {err_0t}")
            res_w["v27_aux2_restoration_check"] = {
                "v27_aux2_mean_1t_bp": ref_m_1t,
                "D_only_beta_times_m_1t_bp": imp_1t,
                "abs_err_1t_bp": err_1t,
                "v27_aux2_mean_0t_bp": ref_m_0t,
                "D_only_beta_times_m_0t_bp": imp_0t,
                "abs_err_0t_bp": err_0t,
            }
            win_out[wk] = res_w
            win_daily[wk] = (idxs, d_w)

        scales_out[tag] = {
            "capital_yuan": cap,
            "daily_v27_aux2_signed_wy_max_err_bp": max_br_err,
            "windows": win_out,
        }
        csv_store[tag] = {
            "prev_nav": prev_navs,
            "m": m_by_day,
            "v27_0t": v27_0t,
            "v27_1t": v27_1t,
            "win_daily": win_daily,
        }

    # 6. Export strictly anonymous daily CSV + lossless gzip (full 308d with BOTH independent ready_268 and independent half fits!)
    csv_info = None
    if out_csv is not None and mode == "full":
        out_csv_path = Path(out_csv)
        gz_path = Path(str(out_csv_path) + ".gz")
        fieldnames = [
            "date", "month", "day_idx",
            "in_warmup_40", "in_ready_268", "in_first_ready_114", "in_second_154",
        ]
        scope_cols = (
            "xx_D", "xx_DS",
            "xy_D_1t", "g_D_1t", "xy_DS_1t", "g_DS_1t",
            "xy_D_0t", "g_D_0t", "xy_DS_0t", "g_DS_0t",
        )
        for tag, _ in ALL_SCALES:
            fieldnames.extend([f"s{tag}_prev_nav", f"s{tag}_m", f"s{tag}_v27_1t", f"s{tag}_v27_0t"])
            for sc_pre in ("f268", "fhalf"):
                for col in scope_cols:
                    fieldnames.append(f"s{tag}_{sc_pre}_{col}")

        # Build lookup maps from day_idx -> (xx, xy, g) for f268 and fhalf (114 | 154)
        day_lookup = {tag: {"f268": {}, "fhalf": {}} for tag, _ in ALL_SCALES}
        for tag, _ in ALL_SCALES:
            wd = csv_store[tag]["win_daily"]
            for wk, sc_pre in (("ready_268", "f268"), ("first_ready_114", "fhalf"), ("second_154", "fhalf")):
                idxs, d_w = wd[wk]
                for l_i, g_i in enumerate(idxs):
                    day_lookup[tag][sc_pre][g_i] = {col: d_w[col][l_i] for col in scope_cols}

        with out_csv_path.open("wt", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for t, d in enumerate(dates):
                row_out = {
                    "date": d, "month": d[:7], "day_idx": t,
                    "in_warmup_40": int(t < 40),
                    "in_ready_268": int(t >= 40),
                    "in_first_ready_114": int(40 <= t < 154),
                    "in_second_154": int(t >= 154),
                }
                for tag, _ in ALL_SCALES:
                    st = csv_store[tag]
                    row_out[f"s{tag}_prev_nav"] = f"{st['prev_nav'][t]:.2f}"
                    row_out[f"s{tag}_m"] = f"{st['m'][t]:.10f}"
                    row_out[f"s{tag}_v27_1t"] = f"{st['v27_1t'][t]:.6f}"
                    row_out[f"s{tag}_v27_0t"] = f"{st['v27_0t'][t]:.6f}"
                    for sc_pre in ("f268", "fhalf"):
                        rec = day_lookup[tag][sc_pre].get(t)
                        for col in scope_cols:
                            val = rec[col] if rec is not None else 0.0
                            row_out[f"s{tag}_{sc_pre}_{col}"] = f"{val:.10f}" if col.startswith("xx_") else f"{val:.8f}"
                w.writerow(row_out)
        csv_info = write_lossless_gzip(out_csv_path, gz_path)

    report = {
        "schema": "withinname-v28-report",
        "mode": mode,
        "sessions": n,
        "capitals_yuan": [cap for _, cap in ALL_SCALES],
        "non_independence_and_scope_notice": {
            "shared_dates_not_independent": "All 4 capital tiers share the exact same 308 dev trading dates; MUST NOT be treated as independent samples.",
            "strictly_readonly_zero_resim_zero_sql": True,
            "no_tuning_no_scale_selection": True,
            "independent_reestimation_per_window": "ready_268, first_ready_114, and second_154 are each estimated completely independently; full-period FE are NEVER reused for sub-windows.",
            "non_trading_return_disclaimer": "WLS-FWL regression coefficients (and beta * mean(m) descriptive scaling) are conditional structural decompositions, NOT executable trading returns.",
        },
        "verification": {
            "reused_v8_cashbridge_6files_shas_verified": cb_shas,
            "reused_v12_exitcapacity_7files_shas_verified": ec_shas,
            "parity_100m_A3_exitcapacity_vs_cashbridge_max_err": max_100m_ec_cb_err,
            "head_roster_identical_across_all_4_scales": True,
            "orders_physical_share_and_fee_audit": {
                **audits,
                "total_price_anomalies": total_anom,
                "total_unattributable_events": total_unattr,
            },
        },
        "scales": scales_out,
        "daily_csv_export": csv_info,
    }
    Path(out_json).write_text(json.dumps(report, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")

    if mode == "full":
        summary = {"mode": mode, "sessions": n, "anomalies": total_anom, "csv_gz_bytes": csv_info["gzip_bytes"] if csv_info else None, "report_json_bytes": Path(out_json).stat().st_size}
        for tag, _ in ALL_SCALES:
            w268 = scales_out[tag]["windows"]["ready_268"]
            p1 = w268["primary_T0_plus_1tick"]
            d = w268["diagnostics"]
            summary[tag] = {
                "eff_var_ratio": round(d["eff_var_ratio_DS_over_D"], 4),
                "switchers_of_total": f"{d['n_stocks_switchers']}/{d['n_stocks_total']} (w={d['weight_share_switchers']*100:.1f}%)",
                "D_1t_beta_t": [round(p1["D_only"]["beta_bp_per_req"], 2), round(p1["D_only"]["t_hac5"], 2)],
                "DS_1t_beta_t": [round(p1["D_plus_S"]["beta_bp_per_req"], 2), round(p1["D_plus_S"]["t_hac5"], 2)],
                "diff_DS_D_1t_t": [round(p1["paired_diff"]["diff_DS_minus_D_bp_per_req"], 2), round(p1["paired_diff"]["t_hac5_DS_minus_D"], 2)],
                "acct_bp_D_vs_DS_1t": [round(p1["D_only"]["implied_account_bp_beta_times_m_mean"], 4), round(p1["D_plus_S"]["implied_account_bp_beta_times_m_mean"], 4)],
            }
        print(json.dumps(summary, indent=2))
    else:
        p_out = {}
        for tag, _ in ALL_SCALES:
            w24 = scales_out[tag]["windows"]["pilot_eval_24"]
            p_out[tag] = {
                "eff_var_ratio": round(w24["diagnostics"]["eff_var_ratio_DS_over_D"], 4),
                "DS_identified": w24["diagnostics"]["DS_identified"],
                "D_1t": round(w24["primary_T0_plus_1tick"]["D_only"]["beta_bp_per_req"], 2),
                "DS_1t": round(w24["primary_T0_plus_1tick"]["D_plus_S"]["beta_bp_per_req"], 2) if w24["diagnostics"]["DS_identified"] else None,
            }
        print(json.dumps({"mode": mode, "sessions": n, "pilot_verified": True, "anomalies": total_anom, "pilot24": p_out}))


if __name__ == "__main__":
    work_ro = Path(sys.argv[1])
    cb_root = Path(sys.argv[2])
    ec_root = Path(sys.argv[3])
    mode = sys.argv[4]
    out_json = Path(sys.argv[5])
    out_csv = Path(sys.argv[6]) if len(sys.argv) > 6 and sys.argv[6] != "-" else None
    build_report(work_ro, cb_root, ec_root, mode, out_json, out_csv)
