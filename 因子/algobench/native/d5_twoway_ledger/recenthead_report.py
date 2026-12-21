"""[recenthead] v27: Strictly read-only timing-vs-trait test on SHA-verified A3 (3% cash) four-scale tail slots.

Tests whether *recent* top-2% head-roster selection (lags 1..20, R) carries timing information beyond
a stock's persistent propensity to enter the top-2% head roster (lags 21..40, D, and total 40-day count c40).

Strictly read-only (zero SQL, zero re-simulation, zero tuning, zero security IDs exported):
  - Reuses v12 exitcapacity (20/30/50M A3 + 100M parity check) & v8 cashbridge (100M A3), SHA-verified.
  - Reuses v22 tailcost (V2TailSlot, assign_day_cost_layers, _matched_day_contrast, summarize_matched_series,
    summarize_group_independent) & v25/v26 replacebase_report (load_alias_accounts, audit_alias_accounts).
  - Point-in-time head roster: full top-2% selection including zero-request slots (NEVER fills), frozen
    strictly through T-1 before evaluating day T, updated after day T.
  - Window definitions (40d warmup days 0..39 isolated; 268 full-history days 40..307):
      R   = 1 iff stock selected in top-2% at least once in [T-20 .. T-1]
      D   = 1 iff stock selected in top-2% at least once in [T-40 .. T-21]
      c40 = exact integer count of top-2% selections in [T-40 .. T-1] (= c_recent + c_distant)
      4 mutually exclusive groups: 00 (R=0,D=0), 01 (R=0,D=1), 10 (R=1,D=0), 11 (R=1,D=1)
  - Primary contrast (ready_268): 10 minus 01 matched within (day, rank_band, pre_tick_cost_layer, exact c40),
    equal-notional scaled by min(R_10, R_01) of positive fee-incl request yuan; unfilled positive requests
    retained; unmatched cells contribute 0; denominator = A3 open-date prev_nav; empty days = 0.
  - Aux 1: drop c40 stratum -> 10 minus 01 matched within (day, rank_band, cost_layer).
  - Aux 2: R=(10+11) minus nonR=(00+01) matched within (day, rank_band, cost_layer), on BOTH ready_268 and ready_288.
  - Reports 0-tick and T0 +1 tick/leg (physical shares), HAC5 & leave-one-month-out, matched/unmatched
    request shares, slices (ready_268, warmup_40, first_ready_114, second_154, old_last60, ready_288, first_ready_134),
    exact 308d tail reconciliation to v26, and compact lossless-gzip anonymous daily CSV (local dir <= 2.0 MiB).
"""
from collections import defaultdict
import csv
import json
import math
from pathlib import Path
from statistics import fmean
import sys

from exitcapacity_report import series_stats
from headcash_report import EXPECTED_CASHBRIDGE_SHAS, verify_sha_map
from priorreach_report import compute_rank_pool_sizes, rank_band_cuts
from replacebase_grid import ALL_SCALES, MISSING_A2_SCALES
from replacebase_report import (
    EXPECTED_EXITCAPACITY_SHAS,
    audit_alias_accounts,
    load_alias_accounts,
)
from restorescale_report import write_lossless_gzip
from tailcost_report import (
    V2TailSlot,
    _matched_day_contrast,
    assign_day_cost_layers,
    summarize_group_independent,
    summarize_matched_series,
)
from tickstress_report import read_projection_factors_and_limits
from verify import read, require

RD_GROUPS = ("00", "01", "10", "11")


def assign_pit_40d_head_history(n_days, head_roster_by_day, tail_slots_by_day, *, recent_win=20, distant_win=20):
    """Strictly point-in-time head-roster history (freeze through T-1, update after T).

    For day t:
      - recent window  = [max(0, t - recent_win) .. t - 1]
      - distant window = [max(0, t - recent_win - distant_win) .. max(0, t - recent_win) - 1]
    Returns list (length n_days) of dict[panel_id] -> {
      'R': 0/1, 'D': 0/1, 'rd': '00'/'01'/'10'/'11',
      'c_recent': int, 'c_distant': int, 'c40': int,
      'ready_20': bool, 'ready_40': bool
    }.
    """
    total_win = recent_win + distant_win
    out = []
    # Maintain exact rolling counts incrementally (O(1) per head-roster entry per day)
    c_rec = defaultdict(int)
    c_dis = defaultdict(int)
    for t in range(n_days):
        # Freeze state through t-1 BEFORE evaluating day t
        r20 = t >= recent_win
        r40 = t >= total_win
        day_map = {}
        for s in tail_slots_by_day[t]:
            pid = s.panel_id
            cr = c_rec.get(pid, 0)
            cd = c_dis.get(pid, 0)
            r_flag = 1 if cr > 0 else 0
            d_flag = 1 if cd > 0 else 0
            day_map[pid] = {
                "R": r_flag,
                "D": d_flag,
                "rd": f"{r_flag}{d_flag}",
                "c_recent": cr,
                "c_distant": cd,
                "c40": cr + cd,
                "ready_20": r20,
                "ready_40": r40,
            }
        out.append(day_map)

        # AFTER evaluating day t, advance rolling windows for day t_next = t + 1:
        # 1) Day t enters recent window [t+1-recent_win .. t]
        for pid in head_roster_by_day[t]:
            c_rec[pid] += 1
        # 2) Day (t - recent_win) moves from recent -> distant (its lag at t+1 is recent_win + 1 = 21)
        shift_idx = t - recent_win
        if shift_idx >= 0:
            for pid in head_roster_by_day[shift_idx]:
                c_rec[pid] -= 1
                if c_rec[pid] == 0:
                    del c_rec[pid]
                c_dis[pid] += 1
        # 3) Day (t - total_win) exits distant window (its lag at t+1 is total_win + 1 = 41)
        drop_idx = t - total_win
        if drop_idx >= 0:
            for pid in head_roster_by_day[drop_idx]:
                c_dis[pid] -= 1
                if c_dis[pid] == 0:
                    del c_dis[pid]
    return out


def matched_day_contrast_with_shares(day_slots, prev_nav, strata_fn, side_fn, left_val, right_val):
    """Wrap tailcost._matched_day_contrast and attach exact request-share & trimmed-excess conservation."""
    base = _matched_day_contrast(day_slots, prev_nav, strata_fn, side_fn, left_val, right_val)
    all_tail_pos_req = 0.0
    left_pos_req = 0.0
    right_pos_req = 0.0
    left_valid_pos_req = 0.0
    right_valid_pos_req = 0.0
    for s in day_slots:
        if s.is_zero_req:
            continue
        all_tail_pos_req += s.req_yuan
        sd = side_fn(s)
        st = strata_fn(s)
        if sd == left_val:
            left_pos_req += s.req_yuan
            if st is not None:
                left_valid_pos_req += s.req_yuan
        elif sd == right_val:
            right_pos_req += s.req_yuan
            if st is not None:
                right_valid_pos_req += s.req_yuan

    m_req = base["matched_req_per_side_yuan"]
    trimmed_left = left_valid_pos_req - base["unmatched_left_req_yuan"] - m_req
    trimmed_right = right_valid_pos_req - base["unmatched_right_req_yuan"] - m_req
    require(trimmed_left >= -1e-6 and trimmed_right >= -1e-6, f"negative trimmed req: {trimmed_left} {trimmed_right}")
    require(
        abs((m_req + trimmed_left + base["unmatched_left_req_yuan"]) - left_valid_pos_req) < 1e-5,
        "left request conservation failed",
    )
    require(
        abs((m_req + trimmed_right + base["unmatched_right_req_yuan"]) - right_valid_pos_req) < 1e-5,
        "right request conservation failed",
    )
    require(
        abs((base["left_0t_bp"] - base["right_0t_bp"]) - base["diff_0t_bp"]) < 1e-11
        and abs((base["left_1t_bp"] - base["right_1t_bp"]) - base["diff_1t_bp"]) < 1e-11,
        "left - right != diff",
    )
    base["all_tail_pos_req_yuan"] = all_tail_pos_req
    base["left_total_pos_req_yuan"] = left_pos_req
    base["right_total_pos_req_yuan"] = right_pos_req
    base["trimmed_excess_left_req_yuan"] = max(trimmed_left, 0.0)
    base["trimmed_excess_right_req_yuan"] = max(trimmed_right, 0.0)
    return base


def summarize_matched_with_shares(day_recs, dates, mask):
    """Reuse tailcost.summarize_matched_series and append exact matched request shares."""
    out = summarize_matched_series(day_recs, dates, mask)
    sub = [r for r, ok in zip(day_recs, mask) if ok]
    m_per = out["matched_req_per_side_fee_incl_yuan_sum"]
    m_both = 2.0 * m_per
    all_req = sum(r["all_tail_pos_req_yuan"] for r in sub)
    l_req = sum(r["left_total_pos_req_yuan"] for r in sub)
    r_req = sum(r["right_total_pos_req_yuan"] for r in sub)
    pair_req = l_req + r_req
    trim_l = sum(r["trimmed_excess_left_req_yuan"] for r in sub)
    trim_r = sum(r["trimmed_excess_right_req_yuan"] for r in sub)
    out.update({
        "matched_req_both_sides_fee_incl_yuan_sum": m_both,
        "left_total_pos_req_fee_incl_yuan_sum": l_req,
        "right_total_pos_req_fee_incl_yuan_sum": r_req,
        "pair_total_pos_req_fee_incl_yuan_sum": pair_req,
        "all_tail_pos_req_fee_incl_yuan_sum": all_req,
        "trimmed_excess_left_req_fee_incl_yuan_sum": trim_l,
        "trimmed_excess_right_req_fee_incl_yuan_sum": trim_r,
        "matched_share_of_left_pos_req": (m_per / l_req) if l_req > 0.0 else None,
        "matched_share_of_right_pos_req": (m_per / r_req) if r_req > 0.0 else None,
        "matched_both_share_of_pair_pos_req": (m_both / pair_req) if pair_req > 0.0 else None,
        "matched_both_share_of_all_tail_pos_req": (m_both / all_req) if all_req > 0.0 else None,
    })
    return out


def recenthead_slices(n, mode):
    if mode == "pilot64":
        require(n == 64, f"pilot64 expects 64 days, got {n}")
        return {
            "pilot_64": [True] * 64,
            "warmup_40": [i < 40 for i in range(64)],
            "pilot_eval_24": [i >= 40 for i in range(64)],
            "ready_44": [i >= 20 for i in range(64)],
        }
    require(n == 308, f"full expects 308 days, got {n}")
    return {
        "dev_308": [True] * 308,
        "warmup_40": [i < 40 for i in range(308)],
        "ready_268": [i >= 40 for i in range(308)],
        "first_ready_114": [40 <= i < 154 for i in range(308)],
        "second_154": [i >= 154 for i in range(308)],
        "old_last60": [i >= 248 for i in range(308)],
        "warmup_20": [i < 20 for i in range(308)],
        "ready_288": [i >= 20 for i in range(308)],
        "first_ready_134": [20 <= i < 154 for i in range(308)],
    }


def build_report(work_ro, cb_root, ec_root, mode, out_json, out_csv=None):
    # 1. Strictly verify ALL full ledger SHAs byte-for-byte before reading!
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
    require(max_100m_ec_cb_err < 1e-9, f"100M A3 exitcapacity vs cashbridge drift {max_100m_ec_cb_err}")

    # 3. Single-pass projection read + reuse v25/v26 full physical-share FIFO lot audit (over full 308d so
    #    any lot opened on day 63 that closes on day 64+ is still closed cleanly with zero unclosed lots!)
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

    # Truncate evaluation window for pilot64 (first 64 trading days = 40d warmup + 24d evaluation) or full 308d
    n = 64 if mode == "pilot64" else 308
    dates = full_dates[:n]
    date_to_idx = {d: i for i, d in enumerate(dates)}
    pool_sizes = compute_rank_pool_sizes(work_ro, dates)

    # 4. Build V2TailSlot arrays for all 4 scales of A3 + full top-2% head roster per day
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
            p = (o["arm"], int(float(o["capital"])))
            tag = pair_to_tag.get(p)
            if tag is None:
                continue
            al = f"A3_{tag}"
            pid = int(o["id"])
            if int(o["head"]) == 1:
                head_roster_by_scale[tag][t].add(pid)
            else:
                k2, k3, k4, k5 = rank_band_cuts(pool_sizes[t])
                j = k2 + len(tail_slots_by_scale[tag][t])
                require(k2 <= j < k5, f"tail index out of range {tag} {o['date']} {j}")
                band = "2-3%" if j < k3 else ("3-4%" if j < k4 else "4-5%")
                filled = float(o["filled"])
                lot = tail_lot_lookup.get((al, o["date"], pid))
                require((lot is not None) == (filled > 0.0), f"lot/filled mismatch {al} {o['date']} {pid}")
                ref_px = refs_list[t].get(pid, math.nan)
                tail_slots_by_scale[tag][t].append(V2TailSlot(
                    day_idx=t,
                    date=o["date"],
                    panel_id=pid,
                    rank_band=band,
                    prev_nav=accounts[al][t]["prev_nav"],
                    raw_req_shares=float(o["raw"]),
                    req_yuan=float(o["reserved"]),
                    limit_yuan=float(o["limit"]),
                    ref_price_yuan=ref_px,
                    filled_shares=filled,
                    entry_yuan_ex_fee=lot["entry_yuan"] if lot is not None else 0.0,
                    net_pnl_0_yuan=(lot["entry_flow"] + lot["exit_flow"]) if lot is not None else 0.0,
                    tick1_fee_yuan=lot["tick1_fee_yuan"] if lot is not None else 0.0,
                    bp1_fee_yuan=lot["bp1_fee_yuan"] if lot is not None else 0.0,
                    carried=bool(lot["carried"]) if lot is not None else False,
                ))

    canonical_head_roster = head_roster_by_scale["100m"]
    for t in range(n):
        k2, _k3, _k4, k5 = rank_band_cuts(pool_sizes[t])
        for tag, _ in ALL_SCALES:
            require(head_roster_by_scale[tag][t] == canonical_head_roster[t], f"head roster diff {tag} day {t}")
            require(len(head_roster_by_scale[tag][t]) == k2, f"head cut mismatch {tag} day {t}")
            require(len(tail_slots_by_scale[tag][t]) == k5 - k2, f"tail cut mismatch {tag} day {t}")

    # 5. Compute PIT 40d history & run all 3 matched contrasts + 4-group profiles across all 4 scales
    slices = recenthead_slices(n, mode)
    scales_out = {}
    daily_export_by_scale = {}

    for tag, cap in ALL_SCALES:
        al = f"A3_{tag}"
        tslots = tail_slots_by_scale[tag]
        hist_assign = assign_pit_40d_head_history(n, canonical_head_roster, tslots, recent_win=20, distant_win=20)

        med_costs = []
        cost_layers = []
        missing_ref_pos_total = 0
        for t in range(n):
            mc, lmap = assign_day_cost_layers(tslots[t])
            med_costs.append(mc)
            cost_layers.append(lmap)
            missing_ref_pos_total += sum(1 for v in lmap.values() if v == "missing_ref")

        p_1001_c40_days = []
        a1_1001_noc40_days = []
        a2_r_nonr_days = []
        daily_rows_scale = []
        max_4grp_add_err_bp = 0.0
        max_4grp_req_err_yuan = 0.0

        for t in range(n):
            pnav = accounts[al][t]["prev_nav"]
            day_s = tslots[t]
            hmap = hist_assign[t]
            cmap = cost_layers[t]

            r_prim = matched_day_contrast_with_shares(
                day_s, pnav,
                strata_fn=lambda s, cm=cmap, hm=hmap: (s.rank_band, cm[s.panel_id], hm[s.panel_id]["c40"]) if cm[s.panel_id] in ("low", "high") else None,
                side_fn=lambda s, hm=hmap: hm[s.panel_id]["rd"],
                left_val="10", right_val="01",
            )
            r_aux1 = matched_day_contrast_with_shares(
                day_s, pnav,
                strata_fn=lambda s, cm=cmap: (s.rank_band, cm[s.panel_id]) if cm[s.panel_id] in ("low", "high") else None,
                side_fn=lambda s, hm=hmap: hm[s.panel_id]["rd"],
                left_val="10", right_val="01",
            )
            r_aux2 = matched_day_contrast_with_shares(
                day_s, pnav,
                strata_fn=lambda s, cm=cmap: (s.rank_band, cm[s.panel_id]) if cm[s.panel_id] in ("low", "high") else None,
                side_fn=lambda s, hm=hmap: "R" if hm[s.panel_id]["R"] == 1 else "nonR",
                left_val="R", right_val="nonR",
            )
            p_1001_c40_days.append(r_prim)
            a1_1001_noc40_days.append(r_aux1)
            a2_r_nonr_days.append(r_aux2)

            inv = 1e4 / pnav
            all_0 = sum(s.net_pnl_0_yuan for s in day_s) * inv
            all_1 = sum(s.net_pnl_1t_yuan for s in day_s) * inv
            all_req = sum(s.req_yuan for s in day_s if s.is_pos_req)
            g0, g1, greq = {}, {}, {}
            for g in RD_GROUPS:
                gs = [s for s in day_s if hmap[s.panel_id]["rd"] == g]
                g0[g] = sum(s.net_pnl_0_yuan for s in gs) * inv
                g1[g] = sum(s.net_pnl_1t_yuan for s in gs) * inv
                greq[g] = sum(s.req_yuan for s in gs if s.is_pos_req)
            max_4grp_add_err_bp = max(
                max_4grp_add_err_bp,
                abs(sum(g0.values()) - all_0),
                abs(sum(g1.values()) - all_1),
            )
            max_4grp_req_err_yuan = max(max_4grp_req_err_yuan, abs(sum(greq.values()) - all_req))

            daily_rows_scale.append({
                "prev_nav": pnav,
                "tail_slots": len(day_s),
                "pos_req_slots": sum(1 for s in day_s if s.is_pos_req),
                "filled_lots": sum(1 for s in day_s if s.is_filled),
                "all_pos_req_y": all_req,
                "all_0t_bp": all_0,
                "all_1t_bp": all_1,
                "g00_0t": g0["00"], "g01_0t": g0["01"], "g10_0t": g0["10"], "g11_0t": g0["11"],
                "g00_1t": g1["00"], "g01_1t": g1["01"], "g10_1t": g1["10"], "g11_1t": g1["11"],
                "g00_req": greq["00"], "g01_req": greq["01"], "g10_req": greq["10"], "g11_req": greq["11"],
                "p_mc": r_prim["matched_cells"], "p_mr": r_prim["matched_req_per_side_yuan"],
                "p_ulr": r_prim["unmatched_left_req_yuan"], "p_urr": r_prim["unmatched_right_req_yuan"],
                "p_l0": r_prim["left_0t_bp"], "p_r0": r_prim["right_0t_bp"], "p_d0": r_prim["diff_0t_bp"],
                "p_l1": r_prim["left_1t_bp"], "p_r1": r_prim["right_1t_bp"], "p_d1": r_prim["diff_1t_bp"],
                "a1_mc": r_aux1["matched_cells"], "a1_mr": r_aux1["matched_req_per_side_yuan"],
                "a1_ulr": r_aux1["unmatched_left_req_yuan"], "a1_urr": r_aux1["unmatched_right_req_yuan"],
                "a1_l0": r_aux1["left_0t_bp"], "a1_r0": r_aux1["right_0t_bp"], "a1_d0": r_aux1["diff_0t_bp"],
                "a1_l1": r_aux1["left_1t_bp"], "a1_r1": r_aux1["right_1t_bp"], "a1_d1": r_aux1["diff_1t_bp"],
                "a2_mc": r_aux2["matched_cells"], "a2_mr": r_aux2["matched_req_per_side_yuan"],
                "a2_ulr": r_aux2["unmatched_left_req_yuan"], "a2_urr": r_aux2["unmatched_right_req_yuan"],
                "a2_l0": r_aux2["left_0t_bp"], "a2_r0": r_aux2["right_0t_bp"], "a2_d0": r_aux2["diff_0t_bp"],
                "a2_l1": r_aux2["left_1t_bp"], "a2_r1": r_aux2["right_1t_bp"], "a2_d1": r_aux2["diff_1t_bp"],
            })

        require(max_4grp_add_err_bp < 1e-10 and max_4grp_req_err_yuan < 1e-4, f"{tag} 4-group conservation failed")
        daily_export_by_scale[tag] = daily_rows_scale

        # Full 308d tail lot reconciliation check vs audit_alias_accounts (identical to v26!)
        tail_filled_tot = sum(1 for ds in tslots for s in ds if s.is_filled)
        tail_entry_tot = sum(s.entry_yuan_ex_fee for ds in tslots for s in ds if s.is_filled)
        tail_pnl0_tot = sum(s.net_pnl_0_yuan for ds in tslots for s in ds if s.is_filled)
        tail_t1_tot = sum(s.tick1_fee_yuan for ds in tslots for s in ds if s.is_filled)
        tail_reconcile = {
            "filled_lots": tail_filled_tot,
            "entry_ex_fee_yuan": tail_entry_tot,
            "net_pnl_0t_yuan": tail_pnl0_tot,
            "tick1_fee_yuan": tail_t1_tot,
            "net_pnl_1t_yuan": tail_pnl0_tot - tail_t1_tot,
        }
        if mode == "full":
            ref_tail = lot_summaries[al]["tail"]
            require(tail_filled_tot == ref_tail["n_lots"], f"{tag} tail lots mismatch {tail_filled_tot} vs {ref_tail['n_lots']}")
            require(abs(tail_entry_tot - ref_tail["entry_yuan"]) < 1e-4, f"{tag} tail entry mismatch")
            require(abs(tail_pnl0_tot - ref_tail["pnl_0_yuan"]) < 1e-4, f"{tag} tail pnl0 mismatch")
            require(abs(tail_t1_tot - ref_tail["tick1_fee_yuan"]) < 1e-4, f"{tag} tail tick1 mismatch")
            tail_reconcile["vs_v26_audit_abs_err_yuan"] = max(
                abs(tail_entry_tot - ref_tail["entry_yuan"]),
                abs(tail_pnl0_tot - ref_tail["pnl_0_yuan"]),
                abs(tail_t1_tot - ref_tail["tick1_fee_yuan"]),
            )

        # Summarize all 3 contrasts & independent 4-group profiles across requested slices
        if mode == "pilot64":
            c_slices_40 = ("pilot_eval_24", "warmup_40", "pilot_64")
            c_slices_20 = ("pilot_eval_24", "ready_44", "warmup_40", "pilot_64")
            g_slices = ("pilot_eval_24", "warmup_40", "pilot_64")
        else:
            c_slices_40 = ("ready_268", "first_ready_114", "second_154", "old_last60", "warmup_40")
            c_slices_20 = ("ready_268", "first_ready_114", "second_154", "old_last60", "ready_288", "first_ready_134", "warmup_40", "warmup_20")
            g_slices = ("ready_268", "first_ready_114", "second_154", "old_last60", "warmup_40", "dev_308")

        contrasts_out = {
            "primary_10_minus_01_band_cost_c40": {sn: summarize_matched_with_shares(p_1001_c40_days, dates, slices[sn]) for sn in c_slices_40},
            "aux1_10_minus_01_band_cost_noc40": {sn: summarize_matched_with_shares(a1_1001_noc40_days, dates, slices[sn]) for sn in c_slices_40},
            "aux2_R_minus_nonR_band_cost": {sn: summarize_matched_with_shares(a2_r_nonr_days, dates, slices[sn]) for sn in c_slices_20},
        }
        groups_out = {}
        for gname, pred in (
            ("all_tail", lambda i, s: True),
            ("00", lambda i, s, hm=hist_assign: hm[i][s.panel_id]["rd"] == "00"),
            ("01", lambda i, s, hm=hist_assign: hm[i][s.panel_id]["rd"] == "01"),
            ("10", lambda i, s, hm=hist_assign: hm[i][s.panel_id]["rd"] == "10"),
            ("11", lambda i, s, hm=hist_assign: hm[i][s.panel_id]["rd"] == "11"),
            ("R_10_plus_11", lambda i, s, hm=hist_assign: hm[i][s.panel_id]["R"] == 1),
            ("nonR_00_plus_01", lambda i, s, hm=hist_assign: hm[i][s.panel_id]["R"] == 0),
        ):
            groups_out[gname] = {sn: summarize_group_independent(tslots, dates, slices[sn], pred) for sn in g_slices}

        # Distribution of c40 inside group 10 and group 01 on ready_268 (diagnostic for common support)
        c40_dist_10 = defaultdict(int)
        c40_dist_01 = defaultdict(int)
        eval_mask = slices["pilot_eval_24"] if mode == "pilot64" else slices["ready_268"]
        for t in range(n):
            if not eval_mask[t]:
                continue
            for s in tslots[t]:
                if s.is_zero_req:
                    continue
                hi = hist_assign[t][s.panel_id]
                if hi["rd"] == "10":
                    c40_dist_10[str(hi["c40"])] += 1
                elif hi["rd"] == "01":
                    c40_dist_01[str(hi["c40"])] += 1

        scales_out[tag] = {
            "capital_yuan": cap,
            "missing_ref_pos_req_slots": missing_ref_pos_total,
            "daily_4group_additive_max_err_bp": max_4grp_add_err_bp,
            "daily_4group_req_max_err_yuan": max_4grp_req_err_yuan,
            "tail_308d_reconciliation": tail_reconcile,
            "pos_req_c40_distribution_eval": {
                "group_10_by_c40": dict(sorted(c40_dist_10.items(), key=lambda kv: int(kv[0]))),
                "group_01_by_c40": dict(sorted(c40_dist_01.items(), key=lambda kv: int(kv[0]))),
            },
            "contrasts": contrasts_out,
            "independent_groups": groups_out,
        }

    # 6. Export strictly anonymous daily CSV + lossless gzip
    csv_info = None
    if out_csv is not None:
        out_csv_path = Path(out_csv)
        gz_path = Path(str(out_csv_path) + ".gz")
        fieldnames = [
            "date", "month", "day_idx",
            "in_warmup_40", "in_ready_268", "in_first_ready_114", "in_second_154", "in_old_last60",
            "in_warmup_20", "in_ready_288", "in_first_ready_134",
        ]
        per_scale_cols = (
            "prev_nav", "tail_slots", "pos_req_slots", "filled_lots", "all_pos_req_y",
            "all_0t_bp", "all_1t_bp",
            "g00_0t", "g01_0t", "g10_0t", "g11_0t",
            "g00_1t", "g01_1t", "g10_1t", "g11_1t",
            "g00_req", "g01_req", "g10_req", "g11_req",
            "p_mc", "p_mr", "p_ulr", "p_urr", "p_l0", "p_r0", "p_d0", "p_l1", "p_r1", "p_d1",
            "a1_mc", "a1_mr", "a1_ulr", "a1_urr", "a1_l0", "a1_r0", "a1_d0", "a1_l1", "a1_r1", "a1_d1",
            "a2_mc", "a2_mr", "a2_ulr", "a2_urr", "a2_l0", "a2_r0", "a2_d0", "a2_l1", "a2_r1", "a2_d1",
        )
        for tag, _ in ALL_SCALES:
            for col in per_scale_cols:
                fieldnames.append(f"s{tag}_{col}")

        int_cols = {"tail_slots", "pos_req_slots", "filled_lots", "p_mc", "a1_mc", "a2_mc"}
        yuan_cols = {"prev_nav", "all_pos_req_y", "g00_req", "g01_req", "g10_req", "g11_req",
                     "p_mr", "p_ulr", "p_urr", "a1_mr", "a1_ulr", "a1_urr", "a2_mr", "a2_ulr", "a2_urr"}

        with out_csv_path.open("wt", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for t, d in enumerate(dates):
                row_out = {
                    "date": d, "month": d[:7], "day_idx": t,
                    "in_warmup_40": int(t < 40),
                    "in_ready_268": int(t >= 40) if mode == "full" else 0,
                    "in_first_ready_114": int(40 <= t < 154) if mode == "full" else 0,
                    "in_second_154": int(t >= 154) if mode == "full" else 0,
                    "in_old_last60": int(t >= 248) if mode == "full" else 0,
                    "in_warmup_20": int(t < 20),
                    "in_ready_288": int(t >= 20) if mode == "full" else 0,
                    "in_first_ready_134": int(20 <= t < 154) if mode == "full" else 0,
                }
                for tag, _ in ALL_SCALES:
                    dr = daily_export_by_scale[tag][t]
                    for col in per_scale_cols:
                        v = dr[col]
                        if col in int_cols:
                            row_out[f"s{tag}_{col}"] = int(v)
                        elif col in yuan_cols:
                            row_out[f"s{tag}_{col}"] = f"{v:.2f}"
                        else:
                            row_out[f"s{tag}_{col}"] = f"{v:.6f}"
                w.writerow(row_out)
        csv_info = write_lossless_gzip(out_csv_path, gz_path)

    report = {
        "schema": "recenthead-v27-report",
        "mode": mode,
        "sessions": n,
        "capitals_yuan": [cap for _, cap in ALL_SCALES],
        "non_independence_and_scope_notice": {
            "shared_dates_not_independent": "All 4 capital tiers share the exact same 308 dev trading dates; MUST NOT be treated as independent samples.",
            "strictly_readonly_zero_resim_zero_sql": True,
            "no_tuning_no_scale_selection": True,
            "arm_and_sleeve": "Original 3% cash A3, D4b AM, daily 2%-5% tail only; open-date lot attribution with fees & carry.",
            "pit_head_roster_rule": "Full top-2% head roster including zero-request slots (never fills), frozen through T-1 before evaluating day T.",
            "pre_order_cost_rule": "pre_tick_bp = 100.0 / projection.reference (strictly pre-open reference price; missing isolated).",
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
            sc = scales_out[tag]
            p = sc["contrasts"]["primary_10_minus_01_band_cost_c40"]["ready_268"]
            a1 = sc["contrasts"]["aux1_10_minus_01_band_cost_noc40"]["ready_268"]
            a2_268 = sc["contrasts"]["aux2_R_minus_nonR_band_cost"]["ready_268"]
            a2_288 = sc["contrasts"]["aux2_R_minus_nonR_band_cost"]["ready_288"]
            summary[tag] = {
                "tail_lots": sc["tail_308d_reconciliation"]["filled_lots"],
                "prim_days_cells": [p["common_support_days"], p["matched_cells_sum"]],
                "prim_0t": [round(p["diff_0t"]["mean_bp"], 4), round(p["diff_0t"]["t_hac5"], 2)],
                "prim_1t": [round(p["diff_1t"]["mean_bp"], 4), round(p["diff_1t"]["t_hac5"], 2)],
                "aux1_0t": [round(a1["diff_0t"]["mean_bp"], 4), round(a1["diff_0t"]["t_hac5"], 2)],
                "aux1_1t": [round(a1["diff_1t"]["mean_bp"], 4), round(a1["diff_1t"]["t_hac5"], 2)],
                "aux2_268_0t": [round(a2_268["diff_0t"]["mean_bp"], 4), round(a2_268["diff_0t"]["t_hac5"], 2)],
                "aux2_288_0t": [round(a2_288["diff_0t"]["mean_bp"], 4), round(a2_288["diff_0t"]["t_hac5"], 2)],
            }
        print(json.dumps(summary, indent=2))
    else:
        ev_days = {tag: scales_out[tag]["contrasts"]["primary_10_minus_01_band_cost_c40"]["pilot_eval_24"]["common_support_days"] for tag, _ in ALL_SCALES}
        print(json.dumps({"mode": mode, "sessions": n, "pilot_verified": True, "anomalies": total_anom, "pilot24_prim_common_days": ev_days}))


if __name__ == "__main__":
    work_ro = Path(sys.argv[1])
    cb_root = Path(sys.argv[2])
    ec_root = Path(sys.argv[3])
    mode = sys.argv[4]
    out_json = Path(sys.argv[5])
    out_csv = Path(sys.argv[6]) if len(sys.argv) > 6 and sys.argv[6] != "-" else None
    build_report(work_ro, cb_root, ec_root, mode, out_json, out_csv)
