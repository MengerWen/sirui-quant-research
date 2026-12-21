"""[lotbridge] v26: Strictly read-only lot-level opening-fill bridge on SHA-verified v25 ledgers.

Compares same-day, same-stock T0 actual opening fills for W2 vs A3 (primary) and W2 vs A2 (auxiliary)
across all 4 frozen capital tiers (20M/30M/50M/100M, shared 308 dev trading dates <= 2025-09-30):
  - Splits by original D4b head (top 2%) vs tail (2%-5%), checking for any cross-group rank shifts.
  - Exact 5-way decomposition per (day, sleeve, pid) using physical opening shares (raw_open_shares):
      1) common_diff        : pro-rata net diff on q_min = min(q_w, q_a)
      2) w_excess_both      : W2 excess shares (q_w - q_min) when both filled
      3) neg_a_excess_both  : -A excess shares -(q_a - q_min) when both filled
      4) only_w             : +W2 when only W2 filled (split by A's unfilled reason: not_selected / zero_req / submitted_unfilled)
      5) neg_only_a         : -A when only A filled (split by W2's unfilled reason: not_selected / zero_req / submitted_unfilled)
  - Both 0-tick and T0 +1 tick/leg (physical shares, exact buy/sell fee multiplier, zero double-counting).
  - Dual bp denominators: own open-date prev_nav AND fixed A open-date prev_nav (with explicit prev_nav drift bridge).
  - Full-period yuan reconciliation to v25 ledgers + explicit quantification of open-date vs event-date T0 timing shift.
  - Daily per-sleeve equal-notional vs residual-size attribution (single-sided 100% -> size; strictly ex-post).
  - Full-period directional unique traded stocks + targeted deep-dives for 100M (-202 stocks) and 30M trading structure.
  - Zero re-simulation, zero SQL, zero tuning, zero security IDs in local exports (<= 2.0 MiB lossless gzip).
"""
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
from statistics import fmean
import sys

from exitcapacity_report import series_stats
from headcash_report import EXPECTED_CASHBRIDGE_SHAS, verify_sha_map
from historylot_report import w2_arm_name
from offscale_report import EXPECTED_HISTORYLOT_SHAS, offscale_slices
from replacebase_grid import ALL_SCALES, MISSING_A2_SCALES
from replacebase_report import (
    EXPECTED_EXITCAPACITY_SHAS,
    audit_alias_accounts,
    load_alias_accounts,
)
from restorescale_report import write_lossless_gzip
from tickstress_report import read_projection_factors_and_limits
from verify import read, require

EPS = 1.0e-6

EXPECTED_REPLACEBASE_SHAS = {
    "pilot": {
        "daily.csv": "1f3ba19f84310be5ba07122abf29c35f279f056f548c358f999f5ba21e988644",
        "daily.csv.cash.csv": "2df16a94f7bde8fcee2d40cef6cd9ae65d44244b8f37e6d47a0b6055ac342de3",
        "daily.csv.d5.csv": "305a23d86ec4bf37a4763478dc7690b0aaf3c7ca790b4b399cc311c9aff7fd41",
        "daily.csv.orders.csv": "403f881298d35ec3a50bb7dd9e379812d37abbabca224061713affd842d94bb4",
        "daily.csv.sales.csv": "d8d16f3d7539e349a1e342aaff15e0b827b03e96039fcfdf47ab6ae00f3bd2db",
        "daily.csv.slots.csv": "923276eb46eaf6dad53c7b7ebb780ee5821a6eafbfd5a8450644f4b4d4a0a4e1",
    },
    "full": {
        "daily.csv": "c7df2bf5ec6deb2ef94b828910104bce7967e57b0a14066da911ec55648045aa",
        "daily.csv.cash.csv": "f02ae15c931d3156d65791e3d57940c44e80bbe15ee6c3cdec0bd73d1ce4a70c",
        "daily.csv.d5.csv": "af3e9d16a9d539841f96f4da90e8cce0cd9721fee73d6e5bea331baa3d1eb174",
        "daily.csv.orders.csv": "827a0985eeaa969da7a22ba791c718ebd98278cdc03e6705584f3f1882a44382",
        "daily.csv.sales.csv": "37e4437ac1953246abe00dcb6d4c3c71001176ccc8a5d33933045ca0a0079b4b",
        "daily.csv.slots.csv": "8ce515cf00204c0f569c567043823b1c075ceaca20672e532d09f39826f95fa3",
    },
}

UNFILLED_REASONS = ("not_selected", "zero_req", "submitted_unfilled")
FIVE_TERMS = ("common_diff", "w_excess_both", "neg_a_excess_both", "only_w", "neg_only_a")
SLEEVES = ("head", "tail", "total")


def load_active_orders_and_slots(root, specs):
    """Read-only extraction of all kind==3 Active orders & slots.csv with 1-to-1 consistency verification.

    Returns:
      active_orders: dict[(date, alias, pid)] -> {head, raw, filled, reserved, blocked, submitted, old, history, depth}
      audit: dict of counts & verification invariants
    """
    pair_to_alias = {(raw_arm, cap): alias for alias, raw_arm, cap in specs}
    slots = {}
    for r in read(root / "daily.csv.slots.csv"):
        p = (r["arm"], int(float(r["capital"])))
        if p not in pair_to_alias:
            continue
        k = (r["date"], pair_to_alias[p], int(r["id"]))
        require(k not in slots, f"duplicate slot key {k}")
        slots[k] = {
            "head": int(r["head"]),
            "blocked": int(r["blocked"]),
            "submitted": int(r["submitted"]),
            "capacity": float(r["capacity"]),
            "allocation": float(r["allocation"]),
            "spent": float(r["spent"]),
        }

    active_orders = {}
    missing_in_slots = head_mismatches = submitted_mismatches = 0
    for r in read(root / "daily.csv.orders.csv"):
        if int(r["kind"]) != 3:
            continue
        p = (r["arm"], int(float(r["capital"])))
        if p not in pair_to_alias:
            continue
        k = (r["date"], pair_to_alias[p], int(r["id"]))
        require(k not in active_orders, f"duplicate active order key {k}")
        head_f = int(r["head"])
        raw = float(r["raw"])
        filled = float(r["filled"])
        sl = slots.get(k)
        if sl is None:
            missing_in_slots += 1
            blocked, submitted = -1, int(raw > 0.0)
        else:
            if sl["head"] != head_f:
                head_mismatches += 1
            if sl["submitted"] != int(raw > 0.0):
                submitted_mismatches += 1
            blocked, submitted = sl["blocked"], sl["submitted"]
        active_orders[k] = {
            "head": head_f,
            "raw": raw,
            "filled": filled,
            "reserved": float(r["reserved"]),
            "old": float(r["old"]),
            "history": float(r["history"]),
            "depth": float(r["depth"]),
            "blocked": blocked,
            "submitted": submitted,
        }

    slots_without_order = len(set(slots.keys()) - set(active_orders.keys()))
    require(
        missing_in_slots == 0 and head_mismatches == 0 and submitted_mismatches == 0 and slots_without_order == 0,
        f"slots/orders mismatch in {root}: miss={missing_in_slots} head={head_mismatches} sub={submitted_mismatches} extra={slots_without_order}",
    )
    return active_orders, {
        "active_order_rows": len(active_orders),
        "slot_rows": len(slots),
        "missing_in_slots": missing_in_slots,
        "slots_without_order": slots_without_order,
        "head_mismatches": head_mismatches,
        "submitted_mismatches": submitted_mismatches,
    }


def build_lot_index(lots, al, proj_by_date, active_orders):
    """Index closed T0 lots by (open_date, pid), attaching verified physical shares raw_open_shares."""
    by_day_pid = {}
    max_raw_vs_order_err = 0.0
    max_nonint_filled_err = 0.0
    non_100_filled_lots = 0
    for l in lots:
        d, pid = l["open_date"], l["pid"]
        k_dp = (d, pid)
        require(k_dp not in by_day_pid, f"multiple active lots same day/pid {al} {k_dp}")
        fac = proj_by_date[d][0][pid]
        require(fac > 0.0, f"non-positive factor {d} {pid}")
        raw_open = l["qty_orig"] * fac
        ord_info = active_orders.get((d, al, pid))
        require(ord_info is not None, f"filled lot missing active order {al} {k_dp}")
        require(ord_info["head"] == l["head"], f"lot vs order head mismatch {al} {k_dp}")
        require(ord_info["filled"] > 0.0, f"filled lot has zero order filled {al} {k_dp}")
        err = abs(raw_open - ord_info["filled"])
        max_raw_vs_order_err = max(max_raw_vs_order_err, err)
        require(err < EPS, f"physical share mismatch {al} {k_dp}: raw_open={raw_open} filled={ord_info['filled']}")
        max_nonint_filled_err = max(max_nonint_filled_err, abs(raw_open - round(raw_open)))
        if abs(raw_open - round(raw_open / 100.0) * 100.0) > EPS:
            non_100_filled_lots += 1
        p0 = l["entry_flow"] + l["exit_flow"]
        t1 = l["tick1_fee_yuan"]
        by_day_pid[k_dp] = {
            "open_date": d,
            "pid": pid,
            "head": l["head"],
            "raw_open_shares": raw_open,
            "qty_orig": l["qty_orig"],
            "entry_yuan": l["entry_yuan"],
            "entry_fee": l["entry_fee"],
            "pnl_0_yuan": p0,
            "tick1_fee_yuan": t1,
            "pnl_1t_yuan": p0 - t1,
            "carried": bool(l["carried"]),
        }
    return by_day_pid, {
        "n_lots": len(by_day_pid),
        "max_raw_vs_order_filled_err": max_raw_vs_order_err,
        "max_nonint_filled_err": max_nonint_filled_err,
        "non_100_filled_lots": non_100_filled_lots,
    }


def classify_unfilled_reason(order_info):
    """Classify unfilled side into not_selected / zero_req / submitted_unfilled (or missing_or_unexpected)."""
    if order_info is None:
        return "not_selected"
    if order_info["raw"] == 0.0:
        return "zero_req"
    if order_info["raw"] > 0.0 and order_info["filled"] == 0.0:
        return "submitted_unfilled"
    return "unexpected_filled_order_without_closed_lot"


def _empty_bucket():
    return {
        "yuan_0t": 0.0,
        "yuan_1t": 0.0,
        "w_yuan_0t": 0.0,
        "a_yuan_0t": 0.0,
        "w_yuan_1t": 0.0,
        "a_yuan_1t": 0.0,
        "lots_w": 0,
        "lots_a": 0,
        "shares_w": 0.0,
        "shares_a": 0.0,
        "notional_w": 0.0,
        "notional_a": 0.0,
    }


def _add_bucket(b, w_y0, a_y0, w_y1, a_y1, lw=0, la=0, sw=0.0, sa=0.0, nw=0.0, na=0.0):
    b["w_yuan_0t"] += w_y0
    b["a_yuan_0t"] += a_y0
    b["yuan_0t"] += w_y0 - a_y0
    b["w_yuan_1t"] += w_y1
    b["a_yuan_1t"] += a_y1
    b["yuan_1t"] += w_y1 - a_y1
    b["lots_w"] += lw
    b["lots_a"] += la
    b["shares_w"] += sw
    b["shares_a"] += sa
    b["notional_w"] += nw
    b["notional_a"] += na


def decompose_day_lots(day_lots_w, day_lots_a, day_orders_w, day_orders_a, prev_nav_w, prev_nav_a):
    """Pure, unit-testable daily decomposition of W vs A T0 opening fills.

    Args:
      day_lots_w / day_lots_a: dict[pid] -> lot dict with {head, raw_open_shares, entry_yuan, pnl_0_yuan, pnl_1t_yuan, carried}
      day_orders_w / day_orders_a: dict[pid] -> order dict with {head, raw, filled} (or missing if not selected)
      prev_nav_w / prev_nav_a: opening prev_nav on open_date for W and A (> 0)

    Returns dict with exact 5-way decomposition (head/tail/total), single-sided reason breakdown,
    equal-notional vs residual-size attribution (head/tail/total), cross-group check, and exact identities.
    """
    require(prev_nav_w > 0.0 and prev_nav_a > 0.0, "non-positive prev_nav")

    # 1. Verify zero head/tail group crossing across orders and lots on this day
    slot_crossings = 0
    for pid in set(day_orders_w.keys()) & set(day_orders_a.keys()):
        if day_orders_w[pid]["head"] != day_orders_a[pid]["head"]:
            slot_crossings += 1
    filled_crossings = 0
    for pid in set(day_lots_w.keys()) & set(day_lots_a.keys()):
        if day_lots_w[pid]["head"] != day_lots_a[pid]["head"]:
            filled_crossings += 1

    # 2. 5-way decomposition by sleeve (head / tail)
    five = {s: {t: _empty_bucket() for t in FIVE_TERMS} for s in ("head", "tail")}
    reasons_only_w = {s: {r: _empty_bucket() for r in UNFILLED_REASONS} for s in ("head", "tail")}
    reasons_only_a = {s: {r: _empty_bucket() for r in UNFILLED_REASONS} for s in ("head", "tail")}
    unexpected_reasons = Counter()
    sleeve_totals = {
        s: {
            "w_y0": 0.0, "a_y0": 0.0, "w_y1": 0.0, "a_y1": 0.0,
            "e_w": 0.0, "e_a": 0.0, "q_w": 0.0, "q_a": 0.0,
            "n_w": 0, "n_a": 0, "n_both": 0, "n_both_w_gt_a": 0, "n_both_a_gt_w": 0, "n_both_eq": 0,
            "n_only_w": 0, "n_only_a": 0, "carried_w": 0, "carried_a": 0,
        }
        for s in ("head", "tail")
    }

    for pid in sorted(set(day_lots_w.keys()) | set(day_lots_a.keys())):
        lw = day_lots_w.get(pid)
        la = day_lots_a.get(pid)
        if lw is not None and la is not None:
            require(lw["head"] == la["head"], f"filled head/tail crossing on pid {pid}")
            s = "head" if lw["head"] == 1 else "tail"
            qw, qa = lw["raw_open_shares"], la["raw_open_shares"]
            require(qw > 0.0 and qa > 0.0, "non-positive physical shares")
            q_min = min(qw, qa)
            fw, fa = q_min / qw, q_min / qa
            st = sleeve_totals[s]
            st["w_y0"] += lw["pnl_0_yuan"]
            st["a_y0"] += la["pnl_0_yuan"]
            st["w_y1"] += lw["pnl_1t_yuan"]
            st["a_y1"] += la["pnl_1t_yuan"]
            st["e_w"] += lw["entry_yuan"]
            st["e_a"] += la["entry_yuan"]
            st["q_w"] += qw
            st["q_a"] += qa
            st["n_w"] += 1
            st["n_a"] += 1
            st["n_both"] += 1
            if lw["carried"]:
                st["carried_w"] += 1
            if la["carried"]:
                st["carried_a"] += 1

            _add_bucket(
                five[s]["common_diff"],
                lw["pnl_0_yuan"] * fw, la["pnl_0_yuan"] * fa,
                lw["pnl_1t_yuan"] * fw, la["pnl_1t_yuan"] * fa,
                lw=1, la=1, sw=q_min, sa=q_min,
                nw=lw["entry_yuan"] * fw, na=la["entry_yuan"] * fa,
            )
            if qw > qa + EPS:
                st["n_both_w_gt_a"] += 1
                _add_bucket(
                    five[s]["w_excess_both"],
                    lw["pnl_0_yuan"] * (1.0 - fw), 0.0,
                    lw["pnl_1t_yuan"] * (1.0 - fw), 0.0,
                    lw=1, la=0, sw=qw - q_min, sa=0.0,
                    nw=lw["entry_yuan"] * (1.0 - fw), na=0.0,
                )
            elif qa > qw + EPS:
                st["n_both_a_gt_w"] += 1
                _add_bucket(
                    five[s]["neg_a_excess_both"],
                    0.0, la["pnl_0_yuan"] * (1.0 - fa),
                    0.0, la["pnl_1t_yuan"] * (1.0 - fa),
                    lw=0, la=1, sw=0.0, sa=qa - q_min,
                    nw=0.0, na=la["entry_yuan"] * (1.0 - fa),
                )
            else:
                st["n_both_eq"] += 1
        elif lw is not None:
            s = "head" if lw["head"] == 1 else "tail"
            st = sleeve_totals[s]
            st["w_y0"] += lw["pnl_0_yuan"]
            st["w_y1"] += lw["pnl_1t_yuan"]
            st["e_w"] += lw["entry_yuan"]
            st["q_w"] += lw["raw_open_shares"]
            st["n_w"] += 1
            st["n_only_w"] += 1
            if lw["carried"]:
                st["carried_w"] += 1
            _add_bucket(
                five[s]["only_w"],
                lw["pnl_0_yuan"], 0.0,
                lw["pnl_1t_yuan"], 0.0,
                lw=1, la=0, sw=lw["raw_open_shares"], sa=0.0,
                nw=lw["entry_yuan"], na=0.0,
            )
            rsn = classify_unfilled_reason(day_orders_a.get(pid))
            if rsn in reasons_only_w[s]:
                _add_bucket(
                    reasons_only_w[s][rsn],
                    lw["pnl_0_yuan"], 0.0,
                    lw["pnl_1t_yuan"], 0.0,
                    lw=1, la=0, sw=lw["raw_open_shares"], sa=0.0,
                    nw=lw["entry_yuan"], na=0.0,
                )
            else:
                unexpected_reasons[f"only_w:{rsn}"] += 1
        else:
            s = "head" if la["head"] == 1 else "tail"
            st = sleeve_totals[s]
            st["a_y0"] += la["pnl_0_yuan"]
            st["a_y1"] += la["pnl_1t_yuan"]
            st["e_a"] += la["entry_yuan"]
            st["q_a"] += la["raw_open_shares"]
            st["n_a"] += 1
            st["n_only_a"] += 1
            if la["carried"]:
                st["carried_a"] += 1
            _add_bucket(
                five[s]["neg_only_a"],
                0.0, la["pnl_0_yuan"],
                0.0, la["pnl_1t_yuan"],
                lw=0, la=1, sw=0.0, sa=la["raw_open_shares"],
                nw=0.0, na=la["entry_yuan"],
            )
            rsn = classify_unfilled_reason(day_orders_w.get(pid))
            if rsn in reasons_only_a[s]:
                _add_bucket(
                    reasons_only_a[s][rsn],
                    0.0, la["pnl_0_yuan"],
                    0.0, la["pnl_1t_yuan"],
                    lw=0, la=1, sw=0.0, sa=la["raw_open_shares"],
                    nw=0.0, na=la["entry_yuan"],
                )
            else:
                unexpected_reasons[f"only_a:{rsn}"] += 1

    # Aggregate total = head + tail
    five["total"] = {}
    for t in FIVE_TERMS:
        b = _empty_bucket()
        for s in ("head", "tail"):
            for k in b:
                b[k] += five[s][t][k]
        five["total"][t] = b

    reasons_only_w["total"] = {}
    reasons_only_a["total"] = {}
    for rsn in UNFILLED_REASONS:
        bw, ba = _empty_bucket(), _empty_bucket()
        for s in ("head", "tail"):
            for k in bw:
                bw[k] += reasons_only_w[s][rsn][k]
                ba[k] += reasons_only_a[s][rsn][k]
        reasons_only_w["total"][rsn] = bw
        reasons_only_a["total"][rsn] = ba

    sleeve_totals["total"] = {
        k: sleeve_totals["head"][k] + sleeve_totals["tail"][k]
        for k in sleeve_totals["head"]
    }

    # 3. Equal-notional vs residual-size attribution per sleeve (single-sided 100% -> residual size; ex-post)
    eq_size = {}
    for s in ("head", "tail"):
        st = sleeve_totals[s]
        ew, ea = st["e_w"], st["e_a"]
        b_eq = _empty_bucket()
        b_sz = _empty_bucket()
        if ew > 0.0 and ea > 0.0:
            emin = min(ew, ea)
            sw, sa = emin / ew, emin / ea
            _add_bucket(
                b_eq,
                st["w_y0"] * sw, st["a_y0"] * sa,
                st["w_y1"] * sw, st["a_y1"] * sa,
                nw=emin, na=emin,
            )
            _add_bucket(
                b_sz,
                st["w_y0"] * (1.0 - sw), st["a_y0"] * (1.0 - sa),
                st["w_y1"] * (1.0 - sw), st["a_y1"] * (1.0 - sa),
                nw=ew - emin, na=ea - emin,
            )
            mode_s = "both_active"
        elif ew > 0.0 or ea > 0.0:
            _add_bucket(
                b_sz,
                st["w_y0"], st["a_y0"],
                st["w_y1"], st["a_y1"],
                nw=ew, na=ea,
            )
            mode_s = "only_w_all_to_size" if ew > 0.0 else "only_a_all_to_size"
        else:
            mode_s = "empty"
        eq_size[s] = {"equal_notional": b_eq, "residual_size": b_sz, "day_mode": mode_s}

    eq_size["total"] = {
        "equal_notional": {
            k: eq_size["head"]["equal_notional"][k] + eq_size["tail"]["equal_notional"][k]
            for k in _empty_bucket()
        },
        "residual_size": {
            k: eq_size["head"]["residual_size"][k] + eq_size["tail"]["residual_size"][k]
            for k in _empty_bucket()
        },
    }

    # 4. Convert every bucket to own prev_nav bp and fixed A prev_nav bp, and verify ALL exact identities!
    def _to_bp(b):
        return {
            "own_0t_bp": (b["w_yuan_0t"] / prev_nav_w - b["a_yuan_0t"] / prev_nav_a) * 1e4,
            "own_1t_bp": (b["w_yuan_1t"] / prev_nav_w - b["a_yuan_1t"] / prev_nav_a) * 1e4,
            "fixA_0t_bp": (b["w_yuan_0t"] - b["a_yuan_0t"]) / prev_nav_a * 1e4,
            "fixA_1t_bp": (b["w_yuan_1t"] - b["a_yuan_1t"]) / prev_nav_a * 1e4,
        }

    five_bp = {s: {t: _to_bp(five[s][t]) for t in FIVE_TERMS} for s in SLEEVES}
    eq_bp = {
        s: {
            "equal_notional": _to_bp(eq_size[s]["equal_notional"]),
            "residual_size": _to_bp(eq_size[s]["residual_size"]),
        }
        for s in SLEEVES
    }
    reasons_w_bp = {s: {r: _to_bp(reasons_only_w[s][r]) for r in UNFILLED_REASONS} for s in SLEEVES}
    reasons_a_bp = {s: {r: _to_bp(reasons_only_a[s][r]) for r in UNFILLED_REASONS} for s in SLEEVES}

    sleeve_bp = {}
    max_id_err_yuan = 0.0
    max_id_err_bp = 0.0
    for s in SLEEVES:
        st = sleeve_totals[s]
        tot_y0 = st["w_y0"] - st["a_y0"]
        tot_y1 = st["w_y1"] - st["a_y1"]
        own_0 = (st["w_y0"] / prev_nav_w - st["a_y0"] / prev_nav_a) * 1e4
        own_1 = (st["w_y1"] / prev_nav_w - st["a_y1"] / prev_nav_a) * 1e4
        fix_0 = tot_y0 / prev_nav_a * 1e4
        fix_1 = tot_y1 / prev_nav_a * 1e4
        drift_0 = st["w_y0"] * (1.0 / prev_nav_w - 1.0 / prev_nav_a) * 1e4
        drift_1 = st["w_y1"] * (1.0 / prev_nav_w - 1.0 / prev_nav_a) * 1e4
        sleeve_bp[s] = {
            "w_own_0t_bp": st["w_y0"] / prev_nav_w * 1e4,
            "a_own_0t_bp": st["a_y0"] / prev_nav_a * 1e4,
            "w_own_1t_bp": st["w_y1"] / prev_nav_w * 1e4,
            "a_own_1t_bp": st["a_y1"] / prev_nav_a * 1e4,
            "own_0t_bp": own_0,
            "own_1t_bp": own_1,
            "fixA_0t_bp": fix_0,
            "fixA_1t_bp": fix_1,
            "nav_drift_0t_bp": drift_0,
            "nav_drift_1t_bp": drift_1,
        }
        # Verify 5-way conservation (yuan, own bp, fixA bp) + equal-notional/size + nav_drift
        max_id_err_yuan = max(
            max_id_err_yuan,
            abs(sum(five[s][t]["yuan_0t"] for t in FIVE_TERMS) - tot_y0),
            abs(sum(five[s][t]["yuan_1t"] for t in FIVE_TERMS) - tot_y1),
            abs((eq_size[s]["equal_notional"]["yuan_0t"] + eq_size[s]["residual_size"]["yuan_0t"]) - tot_y0),
            abs((eq_size[s]["equal_notional"]["yuan_1t"] + eq_size[s]["residual_size"]["yuan_1t"]) - tot_y1),
        )
        max_id_err_bp = max(
            max_id_err_bp,
            abs(sum(five_bp[s][t]["own_0t_bp"] for t in FIVE_TERMS) - own_0),
            abs(sum(five_bp[s][t]["own_1t_bp"] for t in FIVE_TERMS) - own_1),
            abs(sum(five_bp[s][t]["fixA_0t_bp"] for t in FIVE_TERMS) - fix_0),
            abs(sum(five_bp[s][t]["fixA_1t_bp"] for t in FIVE_TERMS) - fix_1),
            abs((eq_bp[s]["equal_notional"]["own_0t_bp"] + eq_bp[s]["residual_size"]["own_0t_bp"]) - own_0),
            abs((eq_bp[s]["equal_notional"]["own_1t_bp"] + eq_bp[s]["residual_size"]["own_1t_bp"]) - own_1),
            abs((eq_bp[s]["equal_notional"]["fixA_0t_bp"] + eq_bp[s]["residual_size"]["fixA_0t_bp"]) - fix_0),
            abs((eq_bp[s]["equal_notional"]["fixA_1t_bp"] + eq_bp[s]["residual_size"]["fixA_1t_bp"]) - fix_1),
            abs((fix_0 + drift_0) - own_0),
            abs((fix_1 + drift_1) - own_1),
        )
        if not unexpected_reasons:
            max_id_err_yuan = max(
                max_id_err_yuan,
                abs(sum(reasons_only_w[s][r]["yuan_0t"] for r in UNFILLED_REASONS) - five[s]["only_w"]["yuan_0t"]),
                abs(sum(reasons_only_a[s][r]["yuan_0t"] for r in UNFILLED_REASONS) - five[s]["neg_only_a"]["yuan_0t"]),
            )

    require(max_id_err_yuan < 1e-6 and max_id_err_bp < 1e-9, f"day identity violated: y={max_id_err_yuan} bp={max_id_err_bp}")
    return {
        "slot_crossings": slot_crossings,
        "filled_crossings": filled_crossings,
        "unexpected_reasons": dict(unexpected_reasons),
        "five_yuan": five,
        "five_bp": five_bp,
        "reasons_only_w_yuan": reasons_only_w,
        "reasons_only_a_yuan": reasons_only_a,
        "reasons_only_w_bp": reasons_w_bp,
        "reasons_only_a_bp": reasons_a_bp,
        "eq_size_yuan": eq_size,
        "eq_size_bp": eq_bp,
        "sleeve_totals": sleeve_totals,
        "sleeve_bp": sleeve_bp,
        "max_id_err_yuan": max_id_err_yuan,
        "max_id_err_bp": max_id_err_bp,
    }


def compute_directional_unique_stocks(lots_w, lots_a, orders_w, orders_a, al_w, al_a):
    """Full-period directional unique traded stocks (W-only, A-only, Both), strictly anonymous (zero pids returned)."""
    w_by_pid = defaultdict(list)
    a_by_pid = defaultdict(list)
    for l in lots_w.values():
        w_by_pid[l["pid"]].append(l)
    for l in lots_a.values():
        a_by_pid[l["pid"]].append(l)

    sw, sa = set(w_by_pid.keys()), set(a_by_pid.keys())
    only_w_pids = sw - sa
    only_a_pids = sa - sw
    both_pids = sw & sa

    def _agg_set(pids, src_by_pid, opp_orders, opp_al):
        p0_by_pid, p1_by_pid = {}, {}
        n_lots = n_head = n_tail = carried = 0
        entry_y = pnl0_y = pnl1_y = tick1_y = 0.0
        head_only_stocks = tail_only_stocks = both_sleeve_stocks = 0
        opp_reason_lots = Counter()
        opp_reason_entry = defaultdict(float)
        opp_reason_pnl0 = defaultdict(float)
        opp_reason_pnl1 = defaultdict(float)
        opp_stock_reason_profile = Counter()
        for pid in pids:
            ll = src_by_pid[pid]
            p0 = sum(x["pnl_0_yuan"] for x in ll)
            p1 = sum(x["pnl_1t_yuan"] for x in ll)
            p0_by_pid[pid] = p0
            p1_by_pid[pid] = p1
            pnl0_y += p0
            pnl1_y += p1
            has_h = any(x["head"] == 1 for x in ll)
            has_t = any(x["head"] == 0 for x in ll)
            if has_h and has_t:
                both_sleeve_stocks += 1
            elif has_h:
                head_only_stocks += 1
            else:
                tail_only_stocks += 1
            rsn_set = set()
            for x in ll:
                n_lots += 1
                if x["head"] == 1:
                    n_head += 1
                else:
                    n_tail += 1
                if x["carried"]:
                    carried += 1
                entry_y += x["entry_yuan"]
                tick1_y += x["tick1_fee_yuan"]
                if opp_orders is not None:
                    rsn = classify_unfilled_reason(opp_orders.get((x["open_date"], opp_al, pid)))
                    opp_reason_lots[rsn] += 1
                    opp_reason_entry[rsn] += x["entry_yuan"]
                    opp_reason_pnl0[rsn] += x["pnl_0_yuan"]
                    opp_reason_pnl1[rsn] += x["pnl_1t_yuan"]
                    rsn_set.add(rsn)
            if opp_orders is not None:
                if len(rsn_set) == 1:
                    opp_stock_reason_profile[f"all_{next(iter(rsn_set))}"] += 1
                else:
                    opp_stock_reason_profile["mixed_" + "+".join(sorted(rsn_set))] += 1
        pos0 = sum(1 for v in p0_by_pid.values() if v > 0.0)
        neg0 = sum(1 for v in p0_by_pid.values() if v < 0.0)
        pos1 = sum(1 for v in p1_by_pid.values() if v > 0.0)
        neg1 = sum(1 for v in p1_by_pid.values() if v < 0.0)
        out = {
            "distinct_stocks": len(pids),
            "head_only_stocks": head_only_stocks,
            "tail_only_stocks": tail_only_stocks,
            "both_head_and_tail_stocks": both_sleeve_stocks,
            "n_lots": n_lots,
            "n_head_lots": n_head,
            "n_tail_lots": n_tail,
            "carried_lots": carried,
            "entry_yuan_ex_fee": entry_y,
            "net_pnl_0t_yuan": pnl0_y,
            "tick1_fee_yuan": tick1_y,
            "net_pnl_1t_yuan": pnl1_y,
            "pos_stocks_0t": pos0,
            "neg_stocks_0t": neg0,
            "pos_stocks_1t": pos1,
            "neg_stocks_1t": neg1,
        }
        if opp_orders is not None:
            out["opposite_arm_unfilled_reasons"] = {
                "lot_counts": dict(opp_reason_lots),
                "entry_yuan_by_reason": dict(opp_reason_entry),
                "net_pnl_0t_yuan_by_reason": dict(opp_reason_pnl0),
                "net_pnl_1t_yuan_by_reason": dict(opp_reason_pnl1),
                "stock_reason_profiles": dict(opp_stock_reason_profile),
            }
        return out, p0_by_pid, p1_by_pid

    w_only_stat, w_only_p0, w_only_p1 = _agg_set(only_w_pids, w_by_pid, orders_a, al_a)
    a_only_stat, a_only_p0, a_only_p1 = _agg_set(only_a_pids, a_by_pid, orders_w, al_w)
    both_w_stat, bw_p0, bw_p1 = _agg_set(both_pids, w_by_pid, None, None)
    both_a_stat, ba_p0, ba_p1 = _agg_set(both_pids, a_by_pid, None, None)

    def _net_pos_bridge(w_all_p, a_all_p, wo_p, ao_p, bw_p, ba_p):
        w_pos = sum(1 for v in w_all_p.values() if v > 0.0)
        a_pos = sum(1 for v in a_all_p.values() if v > 0.0)
        add_wo = sum(1 for v in wo_p.values() if v > 0.0)
        drop_ao = sum(1 for v in ao_p.values() if v > 0.0)
        flip_n2p = sum(1 for pid in both_pids if ba_p[pid] <= 0.0 and bw_p[pid] > 0.0)
        flip_p2n = sum(1 for pid in both_pids if ba_p[pid] > 0.0 and bw_p[pid] <= 0.0)
        delta = w_pos - a_pos
        require(delta == add_wo - drop_ao + flip_n2p - flip_p2n, "net_pos bridge conservation failed")
        return {
            "w_distinct": len(w_all_p),
            "a_distinct": len(a_all_p),
            "delta_distinct": len(w_all_p) - len(a_all_p),
            "w_net_pos": w_pos,
            "a_net_pos": a_pos,
            "delta_net_pos": delta,
            "pos_in_only_w": add_wo,
            "pos_in_only_a": drop_ao,
            "both_flipped_neg_to_pos": flip_n2p,
            "both_flipped_pos_to_neg": flip_p2n,
        }

    w_all_p0 = {**w_only_p0, **bw_p0}
    a_all_p0 = {**a_only_p0, **ba_p0}
    w_all_p1 = {**w_only_p1, **bw_p1}
    a_all_p1 = {**a_only_p1, **ba_p1}
    require(len(sw) - len(sa) == len(only_w_pids) - len(only_a_pids), "distinct bridge conservation")

    return {
        "ex_post_attribution_only": True,
        "only_in_W_not_A": w_only_stat,
        "only_in_A_not_W": a_only_stat,
        "both_W_and_A_W_side": both_w_stat,
        "both_W_and_A_A_side": both_a_stat,
        "cumulative_net_pos_bridge_0t": _net_pos_bridge(w_all_p0, a_all_p0, w_only_p0, a_only_p0, bw_p0, ba_p0),
        "cumulative_net_pos_bridge_1t": _net_pos_bridge(w_all_p1, a_all_p1, w_only_p1, a_only_p1, bw_p1, ba_p1),
    }


def analyze_pair(dates, slices, acc_w, acc_a, lots_w, lots_a, orders_w, orders_a, al_w, al_a, mode):
    """Run full 308d (or 24d pilot) lot-level bridge for one (scale, pair) such as W2 vs A3 or W2 vs A2."""
    lots_w_by_day = defaultdict(dict)
    lots_a_by_day = defaultdict(dict)
    for (d, pid), l in lots_w.items():
        lots_w_by_day[d][pid] = l
    for (d, pid), l in lots_a.items():
        lots_a_by_day[d][pid] = l

    orders_w_by_day = defaultdict(dict)
    orders_a_by_day = defaultdict(dict)
    for (d, al, pid), o in orders_w.items():
        if al == al_w:
            orders_w_by_day[d][pid] = o
    for (d, al, pid), o in orders_a.items():
        if al == al_a:
            orders_a_by_day[d][pid] = o

    day_recs = []
    tot_slot_cross = tot_fill_cross = 0
    unexp_all = Counter()
    max_id_y = max_id_bp = 0.0
    for i, d in enumerate(dates):
        rw, ra = acc_w[i], acc_a[i]
        rec = decompose_day_lots(
            lots_w_by_day[d], lots_a_by_day[d],
            orders_w_by_day[d], orders_a_by_day[d],
            rw["prev_nav"], ra["prev_nav"],
        )
        tot_slot_cross += rec["slot_crossings"]
        tot_fill_cross += rec["filled_crossings"]
        unexp_all.update(rec["unexpected_reasons"])
        max_id_y = max(max_id_y, rec["max_id_err_yuan"])
        max_id_bp = max(max_id_bp, rec["max_id_err_bp"])
        # Attach event-date T0 from v25 original ledger for timing reconciliation
        rec["date"] = d
        rec["w_event_t0_0t_yuan"] = rw["positive_direct"] + rw["buy_carry"]
        rec["a_event_t0_0t_yuan"] = ra["positive_direct"] + ra["buy_carry"]
        rec["w_event_t0_1t_yuan"] = rec["w_event_t0_0t_yuan"] - rw["t0_tick1_fee_yuan"]
        rec["a_event_t0_1t_yuan"] = rec["a_event_t0_0t_yuan"] - ra["t0_tick1_fee_yuan"]
        rec["w_event_t0_0t_bp"] = rw["t0_bp"]
        rec["a_event_t0_0t_bp"] = ra["t0_bp"]
        rec["w_event_t0_1t_bp"] = rw["t0_bp"] - rw["t0_tick1_fee_bp"]
        rec["a_event_t0_1t_bp"] = ra["t0_bp"] - ra["t0_tick1_fee_bp"]
        rec["event_t0_diff_0t_bp"] = rec["w_event_t0_0t_bp"] - rec["a_event_t0_0t_bp"]
        rec["event_t0_diff_1t_bp"] = rec["w_event_t0_1t_bp"] - rec["a_event_t0_1t_bp"]
        rec["event_ex_diff_0t_bp"] = rw["ex_bp"] - ra["ex_bp"]
        rec["event_ex_diff_all1t_bp"] = (rw["ex_bp"] - rw["all_tick1_fee_bp"]) - (ra["ex_bp"] - ra["all_tick1_fee_bp"])
        day_recs.append(rec)

    require(tot_slot_cross == 0 and tot_fill_cross == 0, f"head/tail crossing detected {al_w} vs {al_a}: slot={tot_slot_cross} fill={tot_fill_cross}")
    if mode == "full":
        require(len(unexp_all) == 0, f"unexpected unfilled reasons in full mode: {dict(unexp_all)}")

    # Full-period yuan reconciliation against v25 ledger
    w_open_y0 = sum(r["sleeve_totals"]["total"]["w_y0"] for r in day_recs)
    a_open_y0 = sum(r["sleeve_totals"]["total"]["a_y0"] for r in day_recs)
    w_ev_y0 = sum(r["w_event_t0_0t_yuan"] for r in day_recs)
    a_ev_y0 = sum(r["a_event_t0_0t_yuan"] for r in day_recs)
    w_open_y1 = sum(r["sleeve_totals"]["total"]["w_y1"] for r in day_recs)
    a_open_y1 = sum(r["sleeve_totals"]["total"]["a_y1"] for r in day_recs)
    w_ev_y1 = sum(r["w_event_t0_1t_yuan"] for r in day_recs)
    a_ev_y1 = sum(r["a_event_t0_1t_yuan"] for r in day_recs)
    if mode == "full":
        require(abs(w_open_y0 - w_ev_y0) < 1e-4, f"W full yuan mismatch {al_w}: {w_open_y0} vs {w_ev_y0}")
        require(abs(a_open_y0 - a_ev_y0) < 1e-4, f"A full yuan mismatch {al_a}: {a_open_y0} vs {a_ev_y0}")
        require(abs(w_open_y1 - w_ev_y1) < 1e-4, f"W full 1t yuan mismatch {al_w}: {w_open_y1} vs {w_ev_y1}")
        require(abs(a_open_y1 - a_ev_y1) < 1e-4, f"A full 1t yuan mismatch {al_a}: {a_open_y1} vs {a_ev_y1}")

    days_w_timing_diff = sum(1 for r in day_recs if abs(r["sleeve_totals"]["total"]["w_y0"] - r["w_event_t0_0t_yuan"]) > 1e-4)
    days_a_timing_diff = sum(1 for r in day_recs if abs(r["sleeve_totals"]["total"]["a_y0"] - r["a_event_t0_0t_yuan"]) > 1e-4)

    # Summarize across requested slices (dev_308, first_154, second_154, old_last60, ready_288)
    by_slice = {}
    for sk, mask in slices.items():
        idxs = [i for i, ok in enumerate(mask) if ok]
        sd = [dates[i] for i in idxs]
        sub = [day_recs[i] for i in idxs]

        def _st(vals):
            s = series_stats(vals, sd)
            return {
                "days": s["days"],
                "mean_bp": s["mean_bp"],
                "hac95_bp": s["hac95_bp"],
                "t_hac5": s["t_hac5"],
                "positive_days": s["positive_days"],
                "negative_days": s["negative_days"],
                "zero_days": s["zero_days"],
            }

        sleeves_out = {}
        for s in SLEEVES:
            five_summary = {}
            for t in FIVE_TERMS:
                five_summary[t] = {
                    "own_0t": _st([r["five_bp"][s][t]["own_0t_bp"] for r in sub]),
                    "own_1t": _st([r["five_bp"][s][t]["own_1t_bp"] for r in sub]),
                    "fixA_0t": _st([r["five_bp"][s][t]["fixA_0t_bp"] for r in sub]),
                    "fixA_1t": _st([r["five_bp"][s][t]["fixA_1t_bp"] for r in sub]),
                    "yuan_0t_sum": sum(r["five_yuan"][s][t]["yuan_0t"] for r in sub),
                    "yuan_1t_sum": sum(r["five_yuan"][s][t]["yuan_1t"] for r in sub),
                    "lots_w_sum": sum(r["five_yuan"][s][t]["lots_w"] for r in sub),
                    "lots_a_sum": sum(r["five_yuan"][s][t]["lots_a"] for r in sub),
                    "shares_w_sum": sum(r["five_yuan"][s][t]["shares_w"] for r in sub),
                    "shares_a_sum": sum(r["five_yuan"][s][t]["shares_a"] for r in sub),
                    "notional_w_sum": sum(r["five_yuan"][s][t]["notional_w"] for r in sub),
                    "notional_a_sum": sum(r["five_yuan"][s][t]["notional_a"] for r in sub),
                }

            reasons_w_sum = {}
            reasons_a_sum = {}
            for rsn in UNFILLED_REASONS:
                reasons_w_sum[rsn] = {
                    "lots": sum(r["reasons_only_w_yuan"][s][rsn]["lots_w"] for r in sub),
                    "shares": sum(r["reasons_only_w_yuan"][s][rsn]["shares_w"] for r in sub),
                    "notional_yuan": sum(r["reasons_only_w_yuan"][s][rsn]["notional_w"] for r in sub),
                    "yuan_0t_sum": sum(r["reasons_only_w_yuan"][s][rsn]["yuan_0t"] for r in sub),
                    "yuan_1t_sum": sum(r["reasons_only_w_yuan"][s][rsn]["yuan_1t"] for r in sub),
                    "own_0t_mean_bp": fmean(r["reasons_only_w_bp"][s][rsn]["own_0t_bp"] for r in sub),
                    "own_1t_mean_bp": fmean(r["reasons_only_w_bp"][s][rsn]["own_1t_bp"] for r in sub),
                    "fixA_0t_mean_bp": fmean(r["reasons_only_w_bp"][s][rsn]["fixA_0t_bp"] for r in sub),
                    "fixA_1t_mean_bp": fmean(r["reasons_only_w_bp"][s][rsn]["fixA_1t_bp"] for r in sub),
                }
                reasons_a_sum[rsn] = {
                    "lots": sum(r["reasons_only_a_yuan"][s][rsn]["lots_a"] for r in sub),
                    "shares": sum(r["reasons_only_a_yuan"][s][rsn]["shares_a"] for r in sub),
                    "notional_yuan": sum(r["reasons_only_a_yuan"][s][rsn]["notional_a"] for r in sub),
                    "yuan_0t_sum": sum(r["reasons_only_a_yuan"][s][rsn]["yuan_0t"] for r in sub),
                    "yuan_1t_sum": sum(r["reasons_only_a_yuan"][s][rsn]["yuan_1t"] for r in sub),
                    "own_0t_mean_bp": fmean(r["reasons_only_a_bp"][s][rsn]["own_0t_bp"] for r in sub),
                    "own_1t_mean_bp": fmean(r["reasons_only_a_bp"][s][rsn]["own_1t_bp"] for r in sub),
                    "fixA_0t_mean_bp": fmean(r["reasons_only_a_bp"][s][rsn]["fixA_0t_bp"] for r in sub),
                    "fixA_1t_mean_bp": fmean(r["reasons_only_a_bp"][s][rsn]["fixA_1t_bp"] for r in sub),
                }

            eq_summary = {}
            for k_eq in ("equal_notional", "residual_size"):
                eq_summary[k_eq] = {
                    "own_0t": _st([r["eq_size_bp"][s][k_eq]["own_0t_bp"] for r in sub]),
                    "own_1t": _st([r["eq_size_bp"][s][k_eq]["own_1t_bp"] for r in sub]),
                    "fixA_0t": _st([r["eq_size_bp"][s][k_eq]["fixA_0t_bp"] for r in sub]),
                    "fixA_1t": _st([r["eq_size_bp"][s][k_eq]["fixA_1t_bp"] for r in sub]),
                    "yuan_0t_sum": sum(r["eq_size_yuan"][s][k_eq]["yuan_0t"] for r in sub),
                    "yuan_1t_sum": sum(r["eq_size_yuan"][s][k_eq]["yuan_1t"] for r in sub),
                }
            if s in ("head", "tail"):
                eq_summary["day_mode_counts"] = dict(Counter(r["eq_size_yuan"][s]["day_mode"] for r in sub))

            sleeves_out[s] = {
                "open_diff_own_0t": _st([r["sleeve_bp"][s]["own_0t_bp"] for r in sub]),
                "open_diff_own_1t": _st([r["sleeve_bp"][s]["own_1t_bp"] for r in sub]),
                "open_diff_fixA_0t": _st([r["sleeve_bp"][s]["fixA_0t_bp"] for r in sub]),
                "open_diff_fixA_1t": _st([r["sleeve_bp"][s]["fixA_1t_bp"] for r in sub]),
                "nav_drift_0t_mean_bp": fmean(r["sleeve_bp"][s]["nav_drift_0t_bp"] for r in sub),
                "nav_drift_1t_mean_bp": fmean(r["sleeve_bp"][s]["nav_drift_1t_bp"] for r in sub),
                "w_open_0t_mean_bp": fmean(r["sleeve_bp"][s]["w_own_0t_bp"] for r in sub),
                "a_open_0t_mean_bp": fmean(r["sleeve_bp"][s]["a_own_0t_bp"] for r in sub),
                "w_open_1t_mean_bp": fmean(r["sleeve_bp"][s]["w_own_1t_bp"] for r in sub),
                "a_open_1t_mean_bp": fmean(r["sleeve_bp"][s]["a_own_1t_bp"] for r in sub),
                "counts_and_notional": {
                    "n_w_lots": sum(r["sleeve_totals"][s]["n_w"] for r in sub),
                    "n_a_lots": sum(r["sleeve_totals"][s]["n_a"] for r in sub),
                    "n_both_lots": sum(r["sleeve_totals"][s]["n_both"] for r in sub),
                    "n_both_w_gt_a": sum(r["sleeve_totals"][s]["n_both_w_gt_a"] for r in sub),
                    "n_both_a_gt_w": sum(r["sleeve_totals"][s]["n_both_a_gt_w"] for r in sub),
                    "n_both_eq": sum(r["sleeve_totals"][s]["n_both_eq"] for r in sub),
                    "n_only_w": sum(r["sleeve_totals"][s]["n_only_w"] for r in sub),
                    "n_only_a": sum(r["sleeve_totals"][s]["n_only_a"] for r in sub),
                    "carried_w": sum(r["sleeve_totals"][s]["carried_w"] for r in sub),
                    "carried_a": sum(r["sleeve_totals"][s]["carried_a"] for r in sub),
                    "entry_w_yuan_sum": sum(r["sleeve_totals"][s]["e_w"] for r in sub),
                    "entry_a_yuan_sum": sum(r["sleeve_totals"][s]["e_a"] for r in sub),
                    "shares_w_sum": sum(r["sleeve_totals"][s]["q_w"] for r in sub),
                    "shares_a_sum": sum(r["sleeve_totals"][s]["q_a"] for r in sub),
                    "pnl_w_0t_yuan_sum": sum(r["sleeve_totals"][s]["w_y0"] for r in sub),
                    "pnl_a_0t_yuan_sum": sum(r["sleeve_totals"][s]["a_y0"] for r in sub),
                    "pnl_w_1t_yuan_sum": sum(r["sleeve_totals"][s]["w_y1"] for r in sub),
                    "pnl_a_1t_yuan_sum": sum(r["sleeve_totals"][s]["a_y1"] for r in sub),
                },
                "five_way": five_summary,
                "single_sided_reasons": {
                    "only_w_A_unfilled_reason": reasons_w_sum,
                    "only_a_W_unfilled_reason": reasons_a_sum,
                },
                "ex_post_equal_notional_vs_size": eq_summary,
            }

        # Open-date vs Event-date T0 timing reconciliation on this slice
        ev_t0_0 = [r["event_t0_diff_0t_bp"] for r in sub]
        ev_t0_1 = [r["event_t0_diff_1t_bp"] for r in sub]
        op_t0_0 = [r["sleeve_bp"]["total"]["own_0t_bp"] for r in sub]
        op_t0_1 = [r["sleeve_bp"]["total"]["own_1t_bp"] for r in sub]
        by_slice[sk] = {
            "sleeves": sleeves_out,
            "open_vs_event_date_t0_reconciliation": {
                "open_date_diff_own_0t_mean_bp": fmean(op_t0_0),
                "event_date_t0_diff_0t_mean_bp": fmean(ev_t0_0),
                "open_minus_event_0t_mean_bp": fmean(a - b for a, b in zip(op_t0_0, ev_t0_0)),
                "open_date_diff_own_1t_mean_bp": fmean(op_t0_1),
                "event_date_t0_diff_1t_mean_bp": fmean(ev_t0_1),
                "open_minus_event_1t_mean_bp": fmean(a - b for a, b in zip(op_t0_1, ev_t0_1)),
                "event_date_t0_diff_0t": _st(ev_t0_0),
                "event_date_t0_diff_1t": _st(ev_t0_1),
                "v25_whole_account_ex_diff_0t": _st([r["event_ex_diff_0t_bp"] for r in sub]),
                "v25_whole_account_ex_diff_all1t": _st([r["event_ex_diff_all1t_bp"] for r in sub]),
                "slice_w_open_minus_event_0t_yuan": sum(r["sleeve_totals"]["total"]["w_y0"] - r["w_event_t0_0t_yuan"] for r in sub),
                "slice_a_open_minus_event_0t_yuan": sum(r["sleeve_totals"]["total"]["a_y0"] - r["a_event_t0_0t_yuan"] for r in sub),
            },
        }

    unique_stocks = compute_directional_unique_stocks(lots_w, lots_a, orders_w, orders_a, al_w, al_a)
    reconciliation = {
        "slot_head_tail_crossings": tot_slot_cross,
        "filled_head_tail_crossings": tot_fill_cross,
        "unexpected_unfilled_reasons": dict(unexp_all),
        "max_daily_identity_err_yuan": max_id_y,
        "max_daily_identity_err_bp": max_id_bp,
        "full_period_yuan_reconciliation": {
            "w_open_0t_yuan": w_open_y0,
            "w_v25_event_0t_yuan": w_ev_y0,
            "w_abs_err_0t_yuan": abs(w_open_y0 - w_ev_y0),
            "a_open_0t_yuan": a_open_y0,
            "a_v25_event_0t_yuan": a_ev_y0,
            "a_abs_err_0t_yuan": abs(a_open_y0 - a_ev_y0),
            "w_open_1t_yuan": w_open_y1,
            "w_v25_event_1t_yuan": w_ev_y1,
            "w_abs_err_1t_yuan": abs(w_open_y1 - w_ev_y1),
            "a_open_1t_yuan": a_open_y1,
            "a_v25_event_1t_yuan": a_ev_y1,
            "a_abs_err_1t_yuan": abs(a_open_y1 - a_ev_y1),
            "days_w_open_ne_event_due_to_carry": days_w_timing_diff,
            "days_a_open_ne_event_due_to_carry": days_a_timing_diff,
            "timing_difference_explanation": (
                "Full-period yuan matches v25 daily.csv (positive_direct + buy_carry) identically because terminal_unclosed_lots==0. "
                "Daily and sub-slice bp differences arise solely from carried (T+k) lots: open-date attribution books the entire round-trip PnL "
                "on open_date divided by prev_nav[open_date], whereas event-date T0 books mark/carry realization across exit_date > open_date "
                "divided by prev_nav[exit_date] (and can cross sub-slice boundaries)."
            ),
        },
    }
    return {
        "reconciliation": reconciliation,
        "by_slice": by_slice,
        "directional_unique_stocks_full_period": unique_stocks,
    }, day_recs


def build_report(rb_root, work_ro, cb_root, ec_root, hl_root, mode, out_json, out_csv=None):
    # 1. Verify ALL reused ledgers byte-for-byte via SHA-256 (ZERO re-simulation!)
    rb_shas = verify_sha_map(rb_root, EXPECTED_REPLACEBASE_SHAS[mode], "replacebase_v25")
    cb_shas = verify_sha_map(cb_root, EXPECTED_CASHBRIDGE_SHAS[mode], "cashbridge_v8")
    ec_shas = verify_sha_map(ec_root, EXPECTED_EXITCAPACITY_SHAS[mode], "exitcapacity_v12")
    hl_shas = verify_sha_map(hl_root, EXPECTED_HISTORYLOT_SHAS[mode], "historylot_v23")

    # 2. Load exact 12 accounts (W2, A3, A2 across 20M/30M/50M/100M) + 100M A3 parity check
    rb_specs = [(f"A2_{tag}", f"priority2_5_c2_{tag}", cap) for tag, cap in MISSING_A2_SCALES]
    cb_specs = [
        ("A2_100m", "priority2_5_c2", 100_000_000),
        ("A3_100m", "priority2_5_c3", 100_000_000),
    ]
    ec_specs = (
        [(f"A3_{tag}", "priority2_5_am_c3", cap) for tag, cap in MISSING_A2_SCALES]
        + [("EC_A3_100m_CHK", "priority2_5_am_c3", 100_000_000)]
    )
    hl_specs = [(f"W2_{tag}", w2_arm_name(tag), cap) for tag, cap in ALL_SCALES]

    accounts = {}
    for root, sp in ((rb_root, rb_specs), (cb_root, cb_specs), (ec_root, ec_specs), (hl_root, hl_specs)):
        accounts.update(load_alias_accounts(root, sp))

    dates = [r["date"] for r in accounts["A3_100m"]]
    n = len(dates)
    require((mode == "pilot" and n == 24) or (mode == "full" and n == 308), f"mode/sessions {mode} {n}")
    require(max(dates) <= "2025-09-30", f"dev cutoff exceeded {max(dates)}")
    for al, arr in accounts.items():
        require([r["date"] for r in arr] == dates, f"date align {al}")

    max_100m_a3_ec_cb_err = max(
        max(abs(rc["nav"] - re_["nav"]), abs(rc["ex_bp"] - re_["ex_bp"]))
        for rc, re_ in zip(accounts["A3_100m"], accounts["EC_A3_100m_CHK"], strict=True)
    )
    require(max_100m_a3_ec_cb_err < 1e-9, f"100M A3 exitcapacity vs cashbridge drift {max_100m_a3_ec_cb_err}")

    # 3. Single-pass projection read + reuse v25 audit_alias_accounts + load 1-to-1 active orders/slots
    n_sz = len((work_ro / "codes.txt").read_text(encoding="utf-8").split())
    factors_list, _refs, lim_dn_list, lim_up_list, _rets = read_projection_factors_and_limits(work_ro, dates, n_sz)
    proj_by_date = {d: (factors_list[i], lim_up_list[i], lim_dn_list[i]) for i, d in enumerate(dates)}

    audits, lot_summaries, stock_maps = {}, {}, {}
    active_orders = {}
    slot_order_audits = {}
    for label, root, sp in (
        ("reused_v25_replacebase_A2", rb_root, rb_specs),
        ("reused_v8_cashbridge_100m_A2_A3", cb_root, cb_specs),
        ("reused_v12_exitcapacity_A3", ec_root, ec_specs[:3]),
        ("reused_v23_historylot_W2", hl_root, hl_specs),
    ):
        au, ls, sm = audit_alias_accounts(root, sp, accounts, proj_by_date)
        audits[label] = au
        lot_summaries.update(ls)
        stock_maps.update(sm)
        ao, so_au = load_active_orders_and_slots(root, sp)
        active_orders.update(ao)
        slot_order_audits[label] = so_au

    total_anom = sum(a["price_anomalies"] for a in audits.values())
    total_unattr = sum(a["unattributable_events"] for a in audits.values())
    require(total_anom == 0 and total_unattr == 0, "price anomalies or unattributable events")

    # Build verified physical-share lot indices per alias
    lot_indices = {}
    lot_index_audits = {}
    for tag, _ in ALL_SCALES:
        for pre in ("W2", "A3", "A2"):
            al = f"{pre}_{tag}"
            if mode == "full":
                require(lot_summaries[al]["terminal_unclosed_lots"] == 0, f"unclosed lots in full mode {al}")
            idx, idx_au = build_lot_index(stock_maps[al]["all"]["lots"], al, proj_by_date, active_orders)
            lot_indices[al] = idx
            lot_index_audits[al] = idx_au

    # 4. Run full decomposition for all 4 scales × {W2_vs_A3 (primary), W2_vs_A2 (auxiliary)}
    raw_slices = offscale_slices(n)
    slices = {k: raw_slices[k] for k in ("dev_308", "first_154", "second_154", "old_last60", "ready_288") if k in raw_slices}
    if mode == "pilot":
        slices = {"pilot_24": [True] * n}

    scales_out = {}
    daily_pairs = {}
    for tag, cap in ALL_SCALES:
        w_al, a3_al, a2_al = f"W2_{tag}", f"A3_{tag}", f"A2_{tag}"
        res_a3, recs_a3 = analyze_pair(
            dates, slices, accounts[w_al], accounts[a3_al],
            lot_indices[w_al], lot_indices[a3_al],
            active_orders, active_orders, w_al, a3_al, mode,
        )
        res_a2, recs_a2 = analyze_pair(
            dates, slices, accounts[w_al], accounts[a2_al],
            lot_indices[w_al], lot_indices[a2_al],
            active_orders, active_orders, w_al, a2_al, mode,
        )
        daily_pairs[(tag, "W2_vs_A3")] = recs_a3
        daily_pairs[(tag, "W2_vs_A2")] = recs_a2
        scales_out[tag] = {
            "capital_yuan": cap,
            "primary_W2_vs_A3": res_a3,
            "auxiliary_W2_vs_A2": res_a2,
        }

    # 5. Special targeted diagnostics (100M -202 stocks & 30M trading structure)
    special_diagnostics = {}
    if mode == "full":
        u100 = scales_out["100m"]["primary_W2_vs_A3"]["directional_unique_stocks_full_period"]
        s100_308 = scales_out["100m"]["primary_W2_vs_A3"]["by_slice"]["dev_308"]["sleeves"]
        require(u100["cumulative_net_pos_bridge_0t"]["delta_distinct"] == -202,
                f"expected 100m W2-A3 delta_distinct == -202, got {u100['cumulative_net_pos_bridge_0t']['delta_distinct']}")
        special_diagnostics["100m_minus_202_stocks_W2_vs_A3"] = {
            "w2_distinct_stocks": u100["cumulative_net_pos_bridge_0t"]["w_distinct"],
            "a3_distinct_stocks": u100["cumulative_net_pos_bridge_0t"]["a_distinct"],
            "delta_distinct_stocks": u100["cumulative_net_pos_bridge_0t"]["delta_distinct"],
            "only_in_W2_not_A3": u100["only_in_W_not_A"],
            "only_in_A3_not_W2": u100["only_in_A_not_W"],
            "cumulative_net_pos_bridge_0t": u100["cumulative_net_pos_bridge_0t"],
            "cumulative_net_pos_bridge_1t": u100["cumulative_net_pos_bridge_1t"],
            "dev_308_tail_only_a_reasons": s100_308["tail"]["single_sided_reasons"]["only_a_W_unfilled_reason"],
            "dev_308_head_only_a_reasons": s100_308["head"]["single_sided_reasons"]["only_a_W_unfilled_reason"],
            "dev_308_total_five_way_own_0t_bp": {t: s100_308["total"]["five_way"][t]["own_0t"]["mean_bp"] for t in FIVE_TERMS},
            "dev_308_total_five_way_own_1t_bp": {t: s100_308["total"]["five_way"][t]["own_1t"]["mean_bp"] for t in FIVE_TERMS},
        }
        s30_a3 = scales_out["30m"]["primary_W2_vs_A3"]["by_slice"]["dev_308"]
        s30_a2 = scales_out["30m"]["auxiliary_W2_vs_A2"]["by_slice"]["dev_308"]
        special_diagnostics["30m_trading_structure"] = {
            "W2_vs_A3_dev_308": {
                "whole_account_ex_diff_0t_bp": s30_a3["open_vs_event_date_t0_reconciliation"]["v25_whole_account_ex_diff_0t"]["mean_bp"],
                "whole_account_ex_diff_all1t_bp": s30_a3["open_vs_event_date_t0_reconciliation"]["v25_whole_account_ex_diff_all1t"]["mean_bp"],
                "event_t0_diff_0t_bp": s30_a3["open_vs_event_date_t0_reconciliation"]["event_date_t0_diff_0t_mean_bp"],
                "open_t0_diff_own_0t_bp": s30_a3["open_vs_event_date_t0_reconciliation"]["open_date_diff_own_0t_mean_bp"],
                "open_t0_diff_own_1t_bp": s30_a3["open_vs_event_date_t0_reconciliation"]["open_date_diff_own_1t_mean_bp"],
                "head_entry_w_vs_a_yuan": [s30_a3["sleeves"]["head"]["counts_and_notional"]["entry_w_yuan_sum"], s30_a3["sleeves"]["head"]["counts_and_notional"]["entry_a_yuan_sum"]],
                "tail_entry_w_vs_a_yuan": [s30_a3["sleeves"]["tail"]["counts_and_notional"]["entry_w_yuan_sum"], s30_a3["sleeves"]["tail"]["counts_and_notional"]["entry_a_yuan_sum"]],
                "head_five_way_own_0t_bp": {t: s30_a3["sleeves"]["head"]["five_way"][t]["own_0t"]["mean_bp"] for t in FIVE_TERMS},
                "head_five_way_own_1t_bp": {t: s30_a3["sleeves"]["head"]["five_way"][t]["own_1t"]["mean_bp"] for t in FIVE_TERMS},
                "tail_five_way_own_0t_bp": {t: s30_a3["sleeves"]["tail"]["five_way"][t]["own_0t"]["mean_bp"] for t in FIVE_TERMS},
                "tail_five_way_own_1t_bp": {t: s30_a3["sleeves"]["tail"]["five_way"][t]["own_1t"]["mean_bp"] for t in FIVE_TERMS},
                "head_eq_vs_size_own_0t_bp": {
                    "equal_notional": s30_a3["sleeves"]["head"]["ex_post_equal_notional_vs_size"]["equal_notional"]["own_0t"]["mean_bp"],
                    "residual_size": s30_a3["sleeves"]["head"]["ex_post_equal_notional_vs_size"]["residual_size"]["own_0t"]["mean_bp"],
                },
                "tail_eq_vs_size_own_0t_bp": {
                    "equal_notional": s30_a3["sleeves"]["tail"]["ex_post_equal_notional_vs_size"]["equal_notional"]["own_0t"]["mean_bp"],
                    "residual_size": s30_a3["sleeves"]["tail"]["ex_post_equal_notional_vs_size"]["residual_size"]["own_0t"]["mean_bp"],
                },
                "head_eq_vs_size_own_1t_bp": {
                    "equal_notional": s30_a3["sleeves"]["head"]["ex_post_equal_notional_vs_size"]["equal_notional"]["own_1t"]["mean_bp"],
                    "residual_size": s30_a3["sleeves"]["head"]["ex_post_equal_notional_vs_size"]["residual_size"]["own_1t"]["mean_bp"],
                },
                "tail_eq_vs_size_own_1t_bp": {
                    "equal_notional": s30_a3["sleeves"]["tail"]["ex_post_equal_notional_vs_size"]["equal_notional"]["own_1t"]["mean_bp"],
                    "residual_size": s30_a3["sleeves"]["tail"]["ex_post_equal_notional_vs_size"]["residual_size"]["own_1t"]["mean_bp"],
                },
            },
            "W2_vs_A2_dev_308": {
                "whole_account_ex_diff_0t_bp": s30_a2["open_vs_event_date_t0_reconciliation"]["v25_whole_account_ex_diff_0t"]["mean_bp"],
                "whole_account_ex_diff_all1t_bp": s30_a2["open_vs_event_date_t0_reconciliation"]["v25_whole_account_ex_diff_all1t"]["mean_bp"],
                "event_t0_diff_0t_bp": s30_a2["open_vs_event_date_t0_reconciliation"]["event_date_t0_diff_0t_mean_bp"],
                "open_t0_diff_own_0t_bp": s30_a2["open_vs_event_date_t0_reconciliation"]["open_date_diff_own_0t_mean_bp"],
                "open_t0_diff_own_1t_bp": s30_a2["open_vs_event_date_t0_reconciliation"]["open_date_diff_own_1t_mean_bp"],
                "head_entry_w_vs_a_yuan": [s30_a2["sleeves"]["head"]["counts_and_notional"]["entry_w_yuan_sum"], s30_a2["sleeves"]["head"]["counts_and_notional"]["entry_a_yuan_sum"]],
                "tail_entry_w_vs_a_yuan": [s30_a2["sleeves"]["tail"]["counts_and_notional"]["entry_w_yuan_sum"], s30_a2["sleeves"]["tail"]["counts_and_notional"]["entry_a_yuan_sum"]],
                "head_five_way_own_0t_bp": {t: s30_a2["sleeves"]["head"]["five_way"][t]["own_0t"]["mean_bp"] for t in FIVE_TERMS},
                "head_five_way_own_1t_bp": {t: s30_a2["sleeves"]["head"]["five_way"][t]["own_1t"]["mean_bp"] for t in FIVE_TERMS},
                "tail_five_way_own_0t_bp": {t: s30_a2["sleeves"]["tail"]["five_way"][t]["own_0t"]["mean_bp"] for t in FIVE_TERMS},
                "tail_five_way_own_1t_bp": {t: s30_a2["sleeves"]["tail"]["five_way"][t]["own_1t"]["mean_bp"] for t in FIVE_TERMS},
                "head_eq_vs_size_own_0t_bp": {
                    "equal_notional": s30_a2["sleeves"]["head"]["ex_post_equal_notional_vs_size"]["equal_notional"]["own_0t"]["mean_bp"],
                    "residual_size": s30_a2["sleeves"]["head"]["ex_post_equal_notional_vs_size"]["residual_size"]["own_0t"]["mean_bp"],
                },
                "tail_eq_vs_size_own_0t_bp": {
                    "equal_notional": s30_a2["sleeves"]["tail"]["ex_post_equal_notional_vs_size"]["equal_notional"]["own_0t"]["mean_bp"],
                    "residual_size": s30_a2["sleeves"]["tail"]["ex_post_equal_notional_vs_size"]["residual_size"]["own_0t"]["mean_bp"],
                },
            },
        }

    # 6. Export strictly anonymous incremental daily CSV + lossless gzip
    csv_info = None
    if out_csv is not None:
        out_csv_path = Path(out_csv)
        gz_path = Path(str(out_csv_path) + ".gz")
        fieldnames = [
            "date", "month", "day_idx",
            "in_warmup_20", "in_ready_288", "in_first_154", "in_second_154", "in_old_last60",
        ]
        short_t = {
            "common_diff": "cm", "w_excess_both": "wx", "neg_a_excess_both": "ax",
            "only_w": "ow", "neg_only_a": "oa",
        }
        for tag, _ in ALL_SCALES:
            fieldnames.extend([f"s{tag}_W2_pnav", f"s{tag}_A3_pnav", f"s{tag}_A2_pnav"])
            for pcode, _pkey in (("wa3", "W2_vs_A3"), ("wa2", "W2_vs_A2")):
                p = f"s{tag}_{pcode}"
                fieldnames.extend([
                    f"{p}_ev_t0_0t", f"{p}_ev_t0_1t",
                    f"{p}_op_tot_own_0t", f"{p}_op_tot_own_1t",
                    f"{p}_op_tot_fixA_0t", f"{p}_op_tot_fixA_1t",
                    f"{p}_op_hd_own_0t", f"{p}_op_hd_own_1t",
                    f"{p}_op_tl_own_0t", f"{p}_op_tl_own_1t",
                ])
                for scode, _sname in (("hd", "head"), ("tl", "tail"), ("tot", "total")):
                    for t in FIVE_TERMS:
                        st = short_t[t]
                        fieldnames.extend([
                            f"{p}_{scode}_{st}_own0", f"{p}_{scode}_{st}_own1",
                            f"{p}_{scode}_{st}_fix0", f"{p}_{scode}_{st}_fix1",
                        ])
                for scode, _sname in (("hd", "head"), ("tl", "tail")):
                    fieldnames.extend([
                        f"{p}_{scode}_eq_own0", f"{p}_{scode}_sz_own0",
                        f"{p}_{scode}_eq_own1", f"{p}_{scode}_sz_own1",
                        f"{p}_{scode}_eq_fix0", f"{p}_{scode}_sz_fix0",
                        f"{p}_{scode}_eq_fix1", f"{p}_{scode}_sz_fix1",
                        f"{p}_{scode}_ew_y", f"{p}_{scode}_ea_y",
                    ])

        def _f(v, nd=6):
            return f"{v:.{nd}f}"

        with out_csv_path.open("wt", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for i, d in enumerate(dates):
                row_out = {
                    "date": d, "month": d[:7], "day_idx": i,
                    "in_warmup_20": int(i < 20), "in_ready_288": int(i >= 20),
                    "in_first_154": int(i < 154), "in_second_154": int(i >= 154), "in_old_last60": int(i >= 248),
                }
                for tag, _ in ALL_SCALES:
                    row_out[f"s{tag}_W2_pnav"] = _f(accounts[f"W2_{tag}"][i]["prev_nav"], 2)
                    row_out[f"s{tag}_A3_pnav"] = _f(accounts[f"A3_{tag}"][i]["prev_nav"], 2)
                    row_out[f"s{tag}_A2_pnav"] = _f(accounts[f"A2_{tag}"][i]["prev_nav"], 2)
                    for pcode, pkey in (("wa3", "W2_vs_A3"), ("wa2", "W2_vs_A2")):
                        rec = daily_pairs[(tag, pkey)][i]
                        p = f"s{tag}_{pcode}"
                        row_out[f"{p}_ev_t0_0t"] = _f(rec["event_t0_diff_0t_bp"])
                        row_out[f"{p}_ev_t0_1t"] = _f(rec["event_t0_diff_1t_bp"])
                        row_out[f"{p}_op_tot_own_0t"] = _f(rec["sleeve_bp"]["total"]["own_0t_bp"])
                        row_out[f"{p}_op_tot_own_1t"] = _f(rec["sleeve_bp"]["total"]["own_1t_bp"])
                        row_out[f"{p}_op_tot_fixA_0t"] = _f(rec["sleeve_bp"]["total"]["fixA_0t_bp"])
                        row_out[f"{p}_op_tot_fixA_1t"] = _f(rec["sleeve_bp"]["total"]["fixA_1t_bp"])
                        row_out[f"{p}_op_hd_own_0t"] = _f(rec["sleeve_bp"]["head"]["own_0t_bp"])
                        row_out[f"{p}_op_hd_own_1t"] = _f(rec["sleeve_bp"]["head"]["own_1t_bp"])
                        row_out[f"{p}_op_tl_own_0t"] = _f(rec["sleeve_bp"]["tail"]["own_0t_bp"])
                        row_out[f"{p}_op_tl_own_1t"] = _f(rec["sleeve_bp"]["tail"]["own_1t_bp"])
                        for scode, sname in (("hd", "head"), ("tl", "tail"), ("tot", "total")):
                            for t in FIVE_TERMS:
                                st = short_t[t]
                                fb = rec["five_bp"][sname][t]
                                row_out[f"{p}_{scode}_{st}_own0"] = _f(fb["own_0t_bp"])
                                row_out[f"{p}_{scode}_{st}_own1"] = _f(fb["own_1t_bp"])
                                row_out[f"{p}_{scode}_{st}_fix0"] = _f(fb["fixA_0t_bp"])
                                row_out[f"{p}_{scode}_{st}_fix1"] = _f(fb["fixA_1t_bp"])
                        for scode, sname in (("hd", "head"), ("tl", "tail")):
                            eb = rec["eq_size_bp"][sname]
                            row_out[f"{p}_{scode}_eq_own0"] = _f(eb["equal_notional"]["own_0t_bp"])
                            row_out[f"{p}_{scode}_sz_own0"] = _f(eb["residual_size"]["own_0t_bp"])
                            row_out[f"{p}_{scode}_eq_own1"] = _f(eb["equal_notional"]["own_1t_bp"])
                            row_out[f"{p}_{scode}_sz_own1"] = _f(eb["residual_size"]["own_1t_bp"])
                            row_out[f"{p}_{scode}_eq_fix0"] = _f(eb["equal_notional"]["fixA_0t_bp"])
                            row_out[f"{p}_{scode}_sz_fix0"] = _f(eb["residual_size"]["fixA_0t_bp"])
                            row_out[f"{p}_{scode}_eq_fix1"] = _f(eb["equal_notional"]["fixA_1t_bp"])
                            row_out[f"{p}_{scode}_sz_fix1"] = _f(eb["residual_size"]["fixA_1t_bp"])
                            row_out[f"{p}_{scode}_ew_y"] = _f(rec["sleeve_totals"][sname]["e_w"], 2)
                            row_out[f"{p}_{scode}_ea_y"] = _f(rec["sleeve_totals"][sname]["e_a"], 2)
                w.writerow(row_out)
        csv_info = write_lossless_gzip(out_csv_path, gz_path)

    report = {
        "schema": "lotbridge-v26-report",
        "mode": mode,
        "sessions": n,
        "capitals_yuan": [cap for _, cap in ALL_SCALES],
        "non_independence_and_scope_notice": {
            "shared_dates_not_independent": "All 4 capital tiers share the exact same 308 dev trading dates; MUST NOT be treated as independent samples.",
            "strictly_readonly_zero_resim_zero_sql": True,
            "no_tuning_no_scale_selection": True,
            "equal_notional_and_unique_stocks_ex_post_only": True,
            "notional_convention": "Opening filled buy notional ex-fee (entry_yuan); fee-incl scales both arms identically by (1+BUY_FEE), giving identical ratios.",
        },
        "verification": {
            "reused_v25_replacebase_6files_shas_verified": rb_shas,
            "reused_v8_cashbridge_6files_shas_verified": cb_shas,
            "reused_v12_exitcapacity_7files_shas_verified": ec_shas,
            "reused_v23_historylot_12files_shas_verified": hl_shas,
            "parity_100m_A3_exitcapacity_vs_cashbridge_max_err": max_100m_a3_ec_cb_err,
            "slot_vs_active_order_1to1_audits": slot_order_audits,
            "lot_physical_share_index_audits": lot_index_audits,
            "orders_physical_share_and_fee_audit": {
                **audits,
                "total_price_anomalies": total_anom,
                "total_unattributable_events": total_unattr,
            },
        },
        "scales": scales_out,
        "special_diagnostics": special_diagnostics,
        "daily_csv_export": csv_info,
    }
    Path(out_json).write_text(json.dumps(report, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")

    if mode == "full":
        summary = {"mode": mode, "sessions": n, "anomalies": total_anom, "csv_gz_bytes": csv_info["gzip_bytes"] if csv_info else None, "report_json_bytes": Path(out_json).stat().st_size}
        for tag, _ in ALL_SCALES:
            p3 = scales_out[tag]["primary_W2_vs_A3"]["by_slice"]["dev_308"]["sleeves"]["total"]
            p2 = scales_out[tag]["auxiliary_W2_vs_A2"]["by_slice"]["dev_308"]["sleeves"]["total"]
            summary[tag] = {
                "WA3_op0": round(p3["open_diff_own_0t"]["mean_bp"], 4),
                "WA3_op1": round(p3["open_diff_own_1t"]["mean_bp"], 4),
                "WA3_5w0": {t: round(p3["five_way"][t]["own_0t"]["mean_bp"], 4) for t in FIVE_TERMS},
                "WA3_eq_sz0": [round(p3["ex_post_equal_notional_vs_size"]["equal_notional"]["own_0t"]["mean_bp"], 4),
                               round(p3["ex_post_equal_notional_vs_size"]["residual_size"]["own_0t"]["mean_bp"], 4)],
                "WA2_op0": round(p2["open_diff_own_0t"]["mean_bp"], 4),
                "WA2_op1": round(p2["open_diff_own_1t"]["mean_bp"], 4),
            }
        print(json.dumps(summary, indent=2))
    else:
        print(json.dumps({"mode": mode, "sessions": n, "pilot_verified": True, "anomalies": total_anom}))


if __name__ == "__main__":
    rb_root = Path(sys.argv[1])
    work_ro = Path(sys.argv[2])
    cb_root = Path(sys.argv[3])
    ec_root = Path(sys.argv[4])
    hl_root = Path(sys.argv[5])
    mode = sys.argv[6]
    out_json = Path(sys.argv[7])
    out_csv = Path(sys.argv[8]) if len(sys.argv) > 8 and sys.argv[8] != "-" else None
    build_report(rb_root, work_ro, cb_root, ec_root, hl_root, mode, out_json, out_csv)
