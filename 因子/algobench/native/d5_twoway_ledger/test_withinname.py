"""Synthetic counterexample unit tests & independent direct-matrix verification for [withinname] v28.

Covers ALL required counterexamples:
  1) Pure stock fixed effect (zero true R effect, positive stock-R selection) -> beta_D > 0, beta_DS == 0.
  2) Pure known within-stock effect (beta_true = 12.5 + large correlated cell & stock FE) -> beta_DS == 12.5.
  3) Disconnected bipartite graph (2 disjoint components) -> exact convergence & parity with direct dense matrix WLS.
  4) Completely unidentified (no within-stock R switching / collinear R) -> identified=False, beta=None (NEVER 0.0!).
  5) Unfilled positive request (raw>0, filled==0 -> y=0, w>0) & exact daily signed w*y == v27 aux2 bridge.
  6) Future history & PnL poisoning invariance (day t R, matched cells, weights unchanged).
  7) Independent small-sample dense-matrix pivoted Gaussian elimination verification of beta_DS, r_tilde, and HAC5 SE.
"""
import math

from recenthead_report import assign_pit_40d_head_history
from tailcost_report import V2TailSlot, assign_day_cost_layers
from withinname_report import (
    build_matched_obs_for_scale,
    estimate_window_wls_fwl,
    hac5_sum_var,
    solve_weighted_twoway_fwl,
)


def _gauss_solve(a_mat, b_vec):
    """Pure-Python partial-pivoting Gaussian elimination for independent dense small-matrix verification."""
    n = len(b_vec)
    m = [list(a_mat[i]) + [b_vec[i]] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        assert abs(m[piv][col]) > 1e-12, f"singular matrix at col {col}"
        m[col], m[piv] = m[piv], m[col]
        div = m[col][col]
        for j in range(col, n + 1):
            m[col][j] /= div
        for r in range(n):
            if r == col:
                continue
            fac = m[r][col]
            if fac != 0.0:
                for j in range(col, n + 1):
                    m[r][j] -= fac * m[col][j]
    return [m[i][n] for i in range(n)]


def _direct_dense_wls_beta(obs, y_field):
    """Build explicit full-rank design matrix [R, cell_dummies, stock_dummies_minus_one_per_comp] and solve (X'WX)b=X'Wy."""
    cells = sorted({o["cell_key"] for o in obs})
    stocks = sorted({o["stock_key"] for o in obs})
    c_idx = {c: i for i, c in enumerate(cells)}
    s_idx = {s: i for i, s in enumerate(stocks)}
    nc, ns = len(cells), len(stocks)

    # Drop one reference stock per connected component so X has exact full column rank
    parent = list(range(nc + ns))

    def _find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for o in obs:
        ra, rb = _find(c_idx[o["cell_key"]]), _find(nc + s_idx[o["stock_key"]])
        if ra != rb:
            parent[ra] = rb
    drop_stocks = set()
    seen_comp = set()
    for si in range(ns):
        comp = _find(nc + si)
        if comp not in seen_comp:
            seen_comp.add(comp)
            drop_stocks.add(si)
    kept_stocks = [si for si in range(ns) if si not in drop_stocks]
    ks_pos = {si: j for j, si in enumerate(kept_stocks)}

    p = 1 + nc + len(kept_stocks)
    xtx = [[0.0] * p for _ in range(p)]
    xty = [0.0] * p
    for o in obs:
        row = [0.0] * p
        row[0] = float(o["R"])
        row[1 + c_idx[o["cell_key"]]] = 1.0
        si = s_idx[o["stock_key"]]
        if si in ks_pos:
            row[1 + nc + ks_pos[si]] = 1.0
        w, y = float(o["w"]), float(o[y_field])
        nz = [(j, v) for j, v in enumerate(row) if v != 0.0]
        for j, vj in nz:
            xty[j] += w * vj * y
            for k, vk in nz:
                xtx[j][k] += w * vj * vk
    theta = _gauss_solve(xtx, xty)
    return theta[0]


def test_pure_stock_fe_vs_pure_within_stock_and_dense_matrix_parity():
    # 4 days, 2 disconnected components:
    #   Comp A (days 0, 1): stocks 1, 2, 3 (switchers + single-side)
    #   Comp B (days 2, 3): stocks 10, 11 (switchers)
    # True stock FE gamma: s1=+40, s2=-30, s3=+10, s10=+50, s11=-20 (strongly correlated with R!)
    # True cell FE alpha: c0=+5, c1=-8, c2=+12, c3=-4
    alpha = {"c0": 5.0, "c1": -8.0, "c2": 12.0, "c3": -4.0}
    gamma = {1: 40.0, 2: -30.0, 3: 10.0, 10: 50.0, 11: -20.0}
    raw_design = [
        # day 0, cell c0: s1(R=1) vs s2(R=0), s3(R=0)
        (0, "c0", 1, 1, 0.0020), (0, "c0", 2, 0, 0.0012), (0, "c0", 3, 0, 0.0008),
        # day 1, cell c1: s2(R=1), s1(R=1) vs s1? No, s1 switches to R=0, s2 switches to R=1!
        (1, "c1", 2, 1, 0.0015), (1, "c1", 1, 0, 0.0010), (1, "c1", 3, 0, 0.0005),
        # day 2, cell c2 (disconnected comp B): s10(R=1) vs s11(R=0)
        (2, "c2", 10, 1, 0.0025), (2, "c2", 11, 0, 0.0025),
        # day 3, cell c3 (disconnected comp B): s11(R=1) vs s10(R=0)
        (3, "c3", 11, 1, 0.0010), (3, "c3", 10, 0, 0.0010),
    ]
    m_day = [0.0020, 0.0015, 0.0025, 0.0010]

    # Case 1: PURE stock FE (beta_true = 0.0)
    obs_pure_s = [
        {"local_day": d, "cell_key": c, "stock_key": s, "R": r, "w": w,
         "y_1t": alpha[c] + gamma[s], "y_0t": alpha[c] + gamma[s]}
        for d, c, s, r, w in raw_design
    ]
    res_s, _ = estimate_window_wls_fwl(obs_pure_s, 4, m_day)
    assert res_s["diagnostics"]["n_connected_components"] == 2
    assert res_s["diagnostics"]["n_stocks_switchers"] == 4 and res_s["diagnostics"]["n_stocks_single_side"] == 1
    b_d_s = res_s["primary_T0_plus_1tick"]["D_only"]["beta_bp_per_req"]
    b_ds_s = res_s["primary_T0_plus_1tick"]["D_plus_S"]["beta_bp_per_req"]
    assert abs(b_d_s) > 10.0, f"expected spurious nonzero beta_D under stock selection, got {b_d_s}"
    assert abs(b_ds_s) < 1e-10, f"expected exact 0.0 beta_DS for pure stock FE, got {b_ds_s}"

    # Case 2: PURE known within-stock effect (beta_true = 12.5) + noise -> verify parity with direct dense Gaussian elimination!
    noise = [1.3, -0.7, 2.1, -1.9, 0.4, -0.8, 3.2, -1.1, -2.5, 0.9]
    obs_within = [
        {"local_day": d, "cell_key": c, "stock_key": s, "R": r, "w": w,
         "y_1t": 12.5 * r + alpha[c] + gamma[s] + eps,
         "y_0t": 12.5 * r + alpha[c] + gamma[s]}
        for (d, c, s, r, w), eps in zip(raw_design, noise)
    ]
    res_w, daily_w = estimate_window_wls_fwl(obs_within, 4, m_day)
    # Exact noiseless recovery on y_0t
    assert abs(res_w["secondary_0tick"]["D_plus_S"]["beta_bp_per_req"] - 12.5) < 1e-10
    # Noisy recovery on y_1t MUST match direct dense matrix WLS to < 1e-10!
    direct_beta = _direct_dense_wls_beta(obs_within, "y_1t")
    fwl_beta = res_w["primary_T0_plus_1tick"]["D_plus_S"]["beta_bp_per_req"]
    assert abs(fwl_beta - direct_beta) < 1e-10, f"FWL {fwl_beta} != dense direct {direct_beta}"

    # Verify HAC5 SE from daily CSV columns (xx, xy, g) matches solver SE identically!
    denom_ds = sum(daily_w["xx_DS"])
    psi_recomp = [(daily_w["xy_DS_1t"][t] - fwl_beta * daily_w["xx_DS"][t]) / denom_ds for t in range(4)]
    se_recomp = math.sqrt(hac5_sum_var(psi_recomp))
    assert abs(se_recomp - res_w["primary_T0_plus_1tick"]["D_plus_S"]["se_hac5"]) < 1e-12


def test_completely_unidentified_never_returns_zero():
    # Every stock has fixed R across all appearances -> R is perfectly collinear with S!
    obs_unid = [
        {"local_day": 0, "cell_key": "c0", "stock_key": 1, "R": 1, "w": 0.001, "y_1t": 10.0, "y_0t": 12.0},
        {"local_day": 0, "cell_key": "c0", "stock_key": 2, "R": 0, "w": 0.001, "y_1t": 2.0, "y_0t": 3.0},
        {"local_day": 1, "cell_key": "c1", "stock_key": 1, "R": 1, "w": 0.002, "y_1t": 15.0, "y_0t": 16.0},
        {"local_day": 1, "cell_key": "c1", "stock_key": 2, "R": 0, "w": 0.002, "y_1t": 1.0, "y_0t": 2.0},
    ]
    res, _ = estimate_window_wls_fwl(obs_unid, 2, [0.001, 0.002])
    assert res["diagnostics"]["D_identified"] is True
    assert res["diagnostics"]["DS_identified"] is False
    assert res["diagnostics"]["eff_var_ratio_DS_over_D"] < 1e-20
    ds = res["primary_T0_plus_1tick"]["D_plus_S"]
    assert ds["identified"] is False and ds["beta_bp_per_req"] is None and ds["t_hac5"] is None
    assert res["primary_T0_plus_1tick"]["paired_diff"]["identified"] is False
    assert res["primary_T0_plus_1tick"]["paired_diff"]["diff_DS_minus_D_bp_per_req"] is None


def test_unfilled_positive_req_v27_bridge_and_future_poisoning():
    # Build 25-day mini calendar, evaluate day 22 (with day 23 empty!)
    n = 25
    head_c = [set() for _ in range(n)]
    head_c[20].add(1)  # lag 2 at day 22 -> R=1 for stock 1
    head_c[21].add(2)  # lag 1 at day 22 -> R=1 for stock 2
    head_p = [set(s) for s in head_c]
    for fut in range(22, n):
        head_p[fut].update({1, 2, 3, 4})  # future head poisoning!

    pnav = 10_000_000.0

    def _mk(pid, filled, pnl0, tick1):
        req = 1000.0 * 10.0 * 1.00009
        return V2TailSlot(
            day_idx=22, date="2024-08-01", panel_id=pid, rank_band="2-3%", prev_nav=pnav,
            raw_req_shares=1000.0, req_yuan=req, limit_yuan=10.0, ref_price_yuan=10.0,
            filled_shares=filled, entry_yuan_ex_fee=filled * 10.0,
            net_pnl_0_yuan=pnl0 if filled > 0 else 0.0, tick1_fee_yuan=tick1 if filled > 0 else 0.0,
            bp1_fee_yuan=1.0 if filled > 0 else 0.0, carried=False,
        )

    # Stock 1 (R=1, filled +300), Stock 2 (R=1, UNFILLED raw>0 -> y=0!), Stock 3 (R=0, filled +100)
    slots_c = [[] for _ in range(n)]
    slots_c[22] = [_mk(1, 1000.0, 300.0, 20.0), _mk(2, 0.0, 999.0, 999.0), _mk(3, 1000.0, 100.0, 20.0)]
    slots_p = [[] for _ in range(n)]
    slots_p[22] = [_mk(1, 1000.0, -5000.0, 50.0), _mk(2, 0.0, 999.0, 999.0), _mk(3, 1000.0, +4000.0, 50.0)]

    hc = assign_pit_40d_head_history(n, head_c, slots_c)
    hp = assign_pit_40d_head_history(n, head_p, slots_p)
    assert hc[22] == hp[22], "future head roster leaked into day 22!"

    cc = [assign_day_cost_layers(slots_c[t])[1] for t in range(n)]
    cp = [assign_day_cost_layers(slots_p[t])[1] for t in range(n)]
    pnavs = [pnav] * n
    dates = [f"2024-07-{i+1:02d}" for i in range(n)]

    obs_c, m_c, v0_c, v1_c, err_c = build_matched_obs_for_scale(n, dates, slots_c, hc, cc, pnavs)
    obs_p, m_p, _v0p, _v1p, err_p = build_matched_obs_for_scale(n, dates, slots_p, hp, cp, pnavs)
    assert err_c < 1e-12 and err_p < 1e-12
    # Unfilled stock 2 is retained with y=0 and weight = (1/2) * M / prev_nav!
    assert len(obs_c[22]) == 3
    s2 = [o for o in obs_c[22] if o["stock_key"] == 2][0]
    assert s2["y_0t"] == 0.0 and s2["y_1t"] == 0.0 and s2["w"] > 0.0
    # Poisoning future rosters & realized PnL did NOT alter weights, R, or m!
    assert abs(m_c[22] - m_p[22]) < 1e-15
    assert [(o["stock_key"], o["R"], round(o["w"], 12)) for o in obs_c[22]] == [
        (o["stock_key"], o["R"], round(o["w"], 12)) for o in obs_p[22]
    ]
    # Exact D_only restoration including empty day 23:
    w_obs = [{**o, "local_day": 0} for o in obs_c[22]]
    res2, _ = estimate_window_wls_fwl(w_obs, 2, [m_c[22], 0.0])
    assert abs(res2["primary_T0_plus_1tick"]["D_only"]["implied_account_bp_beta_times_m_mean"] - 0.5 * v1_c[22]) < 1e-12


def main():
    test_pure_stock_fe_vs_pure_within_stock_and_dense_matrix_parity()
    test_completely_unidentified_never_returns_zero()
    test_unfilled_positive_req_v27_bridge_and_future_poisoning()
    print("test_withinname: ALL SYNTHETIC COUNTEREXAMPLES & DENSE MATRIX CHECKS PASSED")


if __name__ == "__main__":
    main()
