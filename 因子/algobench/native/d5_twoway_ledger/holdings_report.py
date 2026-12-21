"""Independent verification & anonymous portfolio-level aggregation for [holdings] v3.

1. Verifies byte-for-byte SHA-256 parity of all 6 prefund daily.csv* files
   against pinned baseline hashes (ensuring auditing did not alter baseline).
2. Independently reconstructs daily opening adjusted holdings from
   daily.csv.cash.csv and cross-checks every (date, arm) against
   daily.csv.holdings_check.csv (held_count, sum_opening_old_adj,
   poison_invariance_ok).
3. Verifies mutually exclusive denominator conservation on every single row of
   daily.csv.holdings_daily.csv.
4. Aggregates stock-day, daily distribution, unique-stock cardinality, share,
   and notional/amount metrics across all slices (cold_start_2d, dev_308,
   dev_ex20, dev_ex20_ex924, no_signal_10, short_history_10, full_history_288)
   separately for priority2_5_c3 (primary) and the other 5 prefund accounts.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
import itertools
import json
import math
from pathlib import Path
import statistics

import struct

from verify import CUTOFF, EX924_FIRST, EX924_LAST, key, read, require, sha

PROJECTION_NUM_FIELDS = 52
FIELD_RETIRED = 7

EXPECTED_PREFUND_SHAS = {
    "pilot": {
        "daily.csv": "87f50a9ab875d1b82a4328132b65dae23cef64767b96a9e1bc3caf0256bba226",
        "daily.csv.cash.csv": "d37ae25342e1ee1863bed82610d9b49cff3d0a23ad1b34f0c0aecf942e94ace4",
        "daily.csv.d5.csv": "8c889769af0099b98f96cc29980e7d546ebb6653537d8737622ca0265ac5a5c3",
        "daily.csv.orders.csv": "ba3b847a9a06757d000a368a0036314df62cbece1c94480235e7c211b410ebbb",
        "daily.csv.sales.csv": "b77a795197d08ac3890f47ddbd90dca68d236f1b5c6ef9a345dbaebd1272530c",
        "daily.csv.slots.csv": "e8200de1ca45a6408c97be92358146b97a23a8880908c830c4c2d1082a5f0c4e",
    },
    "full": {
        "daily.csv": "e50b6f82f99d57f3ce0fe4a0b6c596534340215574e821c600c7b2cd84a12028",
        "daily.csv.cash.csv": "e823dc3f9d2af7f77230a0f148064f401ac3a2b5a9002360d8fc2e44ee6228f3",
        "daily.csv.d5.csv": "35d5f50b3e904c7062d560bdf66dd5b016aca9dfa2e027649c5c235c713cd019",
        "daily.csv.orders.csv": "a21a3562f0450e445ab4786fae8877500f2ad1a718a05dc97c758aae7786b123",
        "daily.csv.sales.csv": "25159c44450bb30abb409ec090dbeff51fa182e647107ee9a05fcd4c9b75a0d8",
        "daily.csv.slots.csv": "886be0461302538ae61561075e8a675ce2bfb64097194c767aaed9fdf47dedc5",
    },
}

INT_COLS = (
    "roster_verified",
    "observed_szse",
    "finite_d4b_szse",
    "raw_prior_members",
    "elig_prior_members",
    "tradable_rank_pool",
    "roster_n",
    "in_raw_prior_member",
    "in_elig_prior_member",
    "in_tradable_rank",
    "no_old_non_member",
    "no_old_prior_member",
    "old_missing_factor",
    "old_repair_blocked",
    "old_reduce_exhausted",
    "old_net_odd_lot_only",
    "old_net_sellable_lot",
    "has_actual_old",
    "net_old_gt0",
    "net_old_lot_ge100",
    "lost_data_or_limit",
    "lost_depth_zero",
    "lost_history_zero",
    "surviving_pre_cash",
    "lost_cash_alloc_zero",
    "submitted_active",
    "marginal_depth_zero",
    "marginal_hist_zero",
    "marginal_depth_clips",
    "marginal_hist_clips",
    "ref100k_demand_zero",
    "ref100k_pos_zero_old",
    "ref100k_pos_partial",
    "ref100k_pos_full",
    "ref100k_pos_full_after_caps",
    "lim100k_demand_zero",
    "lim100k_pos_zero_old",
    "lim100k_pos_partial",
    "lim100k_pos_full",
    "lim100k_pos_full_after_caps",
    "alloc_demand_zero",
    "alloc_pos_zero_old",
    "alloc_pos_partial",
    "alloc_pos_full_by_old",
    "alloc_pos_full_by_submitted",
)

FLOAT_COLS = (
    "owned_raw_shares",
    "repair_blocked_shares",
    "reduce_reserved_shares",
    "net_old_raw_shares",
    "odd_lot_lost_shares",
    "net_old_lots_shares",
    "data_limit_lost_shares",
    "depth_lost_shares",
    "history_lost_shares",
    "pre_cash_lots_shares",
    "cash_alloc_lost_shares",
    "submitted_raw_shares",
    "ref100k_target_yuan",
    "ref100k_covered_yuan",
    "owned_val_ref_yuan",
    "net_old_raw_val_ref_yuan",
    "net_old_lots_val_ref_yuan",
    "lim100k_target_yuan",
    "lim100k_covered_yuan",
    "net_old_lots_val_lim_yuan",
    "alloc_target_yuan",
    "alloc_covered_by_old_yuan",
    "alloc_submitted_yuan",
)

SLICES = (
    "cold_start_2d",
    "dev_308",
    "dev_ex20",
    "dev_ex20_ex924",
    "no_signal_10",
    "short_history_10",
    "full_history_288",
)


def verify_baseline_shas(root: Path, phase: str) -> dict[str, dict[str, object]]:
    require(phase in EXPECTED_PREFUND_SHAS, f"Unknown phase {phase}")
    actuals: dict[str, dict[str, object]] = {}
    for fname, exp in EXPECTED_PREFUND_SHAS[phase].items():
        fpath = root / fname
        require(fpath.exists(), f"Missing baseline output {fpath}")
        got = sha(fpath)
        require(got == exp, f"Baseline SHA mismatch for {fname}: got {got}, expected {exp}")
        actuals[fname] = {"sha256": got, "expected": exp, "exact_match": True}
    return actuals


def _retired_ids_by_day(work: Path, calendar: list[str]) -> dict[str, set[int]]:
    proj_dir = work / "projection"
    hdr_fmt = "<10sII7d"
    hdr_size = struct.calcsize(hdr_fmt)
    out: dict[str, set[int]] = {}
    for day in calendar:
        raw = (proj_dir / f"{day}.bin").read_bytes()
        raw_date, nrows, nfields, *_tail = struct.unpack_from(hdr_fmt, raw, 0)
        require(raw_date.decode("ascii") == day and nfields == PROJECTION_NUM_FIELDS, f"Projection {day}")
        obs_off = hdr_size
        mat_off = hdr_size + nrows * 4
        retired: set[int] = set()
        for k in range(nrows):
            (val,) = struct.unpack_from("<d", raw, mat_off + (k * PROJECTION_NUM_FIELDS + FIELD_RETIRED) * 8)
            if math.isfinite(val) and val > 0.0:
                (pid,) = struct.unpack_from("<I", raw, obs_off + k * 4)
                retired.add(int(pid))
        out[day] = retired
    return out


def verify_independent_opening_inventory(
    root: Path, calendar: list[str], work: Path | None = None
) -> dict[str, object]:
    """Independently reconstruct daily opening adjusted shares from cash.csv and match holdings_check.csv."""
    retired_by_day = _retired_ids_by_day(work, calendar) if work is not None else {}
    daily_keys: list[tuple[str, str, int]] = []
    for r in read(root / "daily.csv"):
        daily_keys.append(key(r))

    check_rows: dict[tuple[str, str, int], dict[str, float]] = {}
    poison_ok_count = 0
    for r in read(root / "daily.csv.holdings_check.csv"):
        k = key(r)
        require(k not in check_rows, f"Duplicate holdings_check key {k}")
        pok = int(r["poison_invariance_ok"])
        require(pok == 1, f"Poison invariance failed on {k}")
        poison_ok_count += 1
        check_rows[k] = {
            "held_count": int(r["held_count"]),
            "sum_opening_old_adj": float(r["sum_opening_old_adj"]),
            "sum_opening_old_raw": float(r["sum_opening_old_raw"]),
            "sum_opening_delta_adj": float(r["sum_opening_delta_adj"]),
        }
    require(set(daily_keys) == set(check_rows), "holdings_check key coverage mismatch")

    events = read(root / "daily.csv.cash.csv")
    event_groups = iter(itertools.groupby(events, key=key))
    next_group = next(event_groups, None)

    positions: dict[int, float] = {}
    last_account: tuple[str, int] | None = None
    max_adj_diff = 0.0
    max_held_diff = 0
    zero_opening_day0_accounts = 0
    retired_writeoffs = 0
    checked_rows = 0

    for k in daily_keys:
        if k[1:] != last_account:
            positions = {}
            last_account = k[1:]
        for pid in retired_by_day.get(k[0], ()):
            if pid in positions:
                positions.pop(pid)
                retired_writeoffs += 1
        # Compare reconstructed opening positions (qty > 1e-6) against holdings_check.csv
        reconstructed_held = sum(1 for q in positions.values() if q > 1e-6)
        reconstructed_sum = math.fsum(q for q in positions.values() if q > 1e-6)
        chk = check_rows[k]
        held_diff = abs(reconstructed_held - chk["held_count"])
        adj_diff = abs(reconstructed_sum - chk["sum_opening_old_adj"])
        max_held_diff = max(max_held_diff, held_diff)
        max_adj_diff = max(max_adj_diff, adj_diff)
        if k[0] == calendar[0] and chk["held_count"] == 0 and chk["sum_opening_old_adj"] == 0.0:
            zero_opening_day0_accounts += 1
        checked_rows += 1

        if next_group and next_group[0] == k:
            for ev in next_group[1]:
                pid = int(ev["panel_id"])
                buy = int(ev["buy"])
                qty = float(ev["qty"])
                positions[pid] = positions.get(pid, 0.0) + (qty if buy else -qty)
                if abs(positions[pid]) <= 1e-9:
                    positions.pop(pid, None)
            next_group = next(event_groups, None)

    require(next_group is None, "Unconsumed cash.csv events during opening inventory verification")
    require(
        max_held_diff == 0 and max_adj_diff < 1e-5,
        f"Independent opening_old mismatch: max_held_diff={max_held_diff}, max_adj_diff={max_adj_diff}",
    )
    return {
        "checked_account_days": checked_rows,
        "poison_invariance_ok_account_days": poison_ok_count,
        "zero_opening_day0_accounts": zero_opening_day0_accounts,
        "retired_writeoffs_applied": retired_writeoffs,
        "max_held_count_diff": max_held_diff,
        "max_sum_opening_old_adj_diff": max_adj_diff,
    }


def _safe_div(num: float, den: float) -> float | None:
    return (num / den) if den > 0.0 else None


def _quantile(sorted_vals: list[float], q: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _slice_tags(day_idx: int, date: str) -> list[str]:
    tags = ["dev_308"]
    if day_idx < 2:
        tags.append("cold_start_2d")
    if day_idx >= 20:
        tags.append("dev_ex20")
        if not (EX924_FIRST <= date <= EX924_LAST):
            tags.append("dev_ex20_ex924")
    if day_idx < 10:
        tags.append("no_signal_10")
    elif day_idx < 20:
        tags.append("short_history_10")
    else:
        tags.append("full_history_288")
    return tags


def validate_holdings_row(r: dict[str, object]) -> None:
    rn = r["roster_n"]
    inv_sum = (
        r["no_old_non_member"]
        + r["no_old_prior_member"]
        + r["old_missing_factor"]
        + r["old_repair_blocked"]
        + r["old_reduce_exhausted"]
        + r["old_net_odd_lot_only"]
        + r["old_net_sellable_lot"]
    )
    require(inv_sum == rn, f"Inventory waterfall conservation failed on {r['date']} {r['arm']} {r['roster']}")
    require(
        r["has_actual_old"] == rn - r["no_old_non_member"] - r["no_old_prior_member"],
        "has_actual_old conservation failed",
    )
    require(
        r["net_old_gt0"] == r["old_net_odd_lot_only"] + r["old_net_sellable_lot"],
        "net_old_gt0 conservation failed",
    )
    require(r["net_old_lot_ge100"] == r["old_net_sellable_lot"], "net_old_lot_ge100 mismatch")
    fric_sum = (
        r["lost_data_or_limit"]
        + r["lost_depth_zero"]
        + r["lost_history_zero"]
        + r["surviving_pre_cash"]
    )
    require(
        fric_sum == r["old_net_sellable_lot"],
        f"Friction waterfall conservation failed on {r['date']} {r['arm']} {r['roster']}",
    )
    require(
        r["ref100k_demand_zero"]
        + r["ref100k_pos_zero_old"]
        + r["ref100k_pos_partial"]
        + r["ref100k_pos_full"]
        == rn,
        "ref100k conservation failed",
    )
    require(
        r["lim100k_demand_zero"]
        + r["lim100k_pos_zero_old"]
        + r["lim100k_pos_partial"]
        + r["lim100k_pos_full"]
        == rn,
        "lim100k conservation failed",
    )
    require(
        r["alloc_demand_zero"]
        + r["alloc_pos_zero_old"]
        + r["alloc_pos_partial"]
        + r["alloc_pos_full_by_old"]
        == rn,
        "alloc conservation failed",
    )


def aggregate_holdings(
    root: Path, calendar: list[str], phase: str
) -> dict[str, object]:
    day_to_idx = {d: i for i, d in enumerate(calendar)}
    unique_json = json.loads((root / "daily.csv.holdings_unique.json").read_bytes())

    grouped: dict[tuple[str, str, str], list[dict[str, object]]] = defaultdict(list)
    total_rows = 0
    unverified_rows = 0

    with (root / "daily.csv.holdings_daily.csv").open("rt", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for raw in reader:
            date = raw["date"]
            require("2024-07-01" <= date <= CUTOFF and date in day_to_idx, f"Bad date {date}")
            row: dict[str, object] = {
                "date": date,
                "arm": raw["arm"],
                "capital": int(float(raw["capital"])),
                "roster": raw["roster"],
            }
            for c in INT_COLS:
                row[c] = int(raw[c])
            for c in FLOAT_COLS:
                v = float(raw[c])
                require(math.isfinite(v), f"Non-finite value in {c} on {date}")
                row[c] = v
            validate_holdings_row(row)
            total_rows += 1
            if row["roster_verified"] == 0:
                unverified_rows += 1
            idx = day_to_idx[date]
            for sl in _slice_tags(idx, date):
                grouped[(row["arm"], row["roster"], sl)].append(row)

    summaries: dict[str, dict[str, dict[str, object]]] = defaultdict(lambda: defaultdict(dict))
    for (arm, roster, sl), rows in sorted(grouped.items()):
        verified_rows = [r for r in rows if r["roster_verified"] == 1]
        active_rows = [r for r in verified_rows if r["roster_n"] > 0]
        totals_int = {c: sum(r[c] for r in verified_rows) for c in INT_COLS if c != "roster_verified"}
        totals_flt = {c: math.fsum(r[c] for r in verified_rows) for c in FLOAT_COLS}

        rn = totals_int["roster_n"]
        ref_pos = rn - totals_int["ref100k_demand_zero"]
        lim_pos = rn - totals_int["lim100k_demand_zero"]
        alloc_pos = rn - totals_int["alloc_demand_zero"]

        # Verify slice-level conservation explicitly
        require(
            totals_int["no_old_non_member"]
            + totals_int["no_old_prior_member"]
            + totals_int["old_missing_factor"]
            + totals_int["old_repair_blocked"]
            + totals_int["old_reduce_exhausted"]
            + totals_int["old_net_odd_lot_only"]
            + totals_int["old_net_sellable_lot"]
            == rn,
            "Slice inventory conservation failed",
        )
        require(
            totals_int["lost_data_or_limit"]
            + totals_int["lost_depth_zero"]
            + totals_int["lost_history_zero"]
            + totals_int["surviving_pre_cash"]
            == totals_int["old_net_sellable_lot"],
            "Slice friction conservation failed",
        )

        # Daily rate distributions across active (roster_n > 0) verified days
        def daily_dist(fn):
            vals = sorted(v for v in (fn(r) for r in active_rows) if v is not None)
            if not vals:
                return None
            return {
                "days": len(vals),
                "mean": statistics.fmean(vals),
                "min": vals[0],
                "p10": _quantile(vals, 0.10),
                "median": _quantile(vals, 0.50),
                "p90": _quantile(vals, 0.90),
                "max": vals[-1],
            }

        ukey = f"{arm}|{roster}|{sl}"
        uniq = unique_json.get(
            ukey,
            {
                "unique_roster": 0,
                "unique_has_old": 0,
                "unique_net_old_gt0": 0,
                "unique_net_old_lot": 0,
                "unique_ref100k_full": 0,
                "unique_lim100k_full": 0,
                "unique_alloc_full": 0,
                "unique_submitted": 0,
            },
        )

        summaries[arm][roster][sl] = {
            "days_in_slice": len(rows),
            "verified_days": len(verified_rows),
            "isolated_days": len(rows) - len(verified_rows),
            "active_roster_days": len(active_rows),
            "stock_days": rn,
            "mean_observed_szse": _safe_div(totals_int["observed_szse"], len(verified_rows)),
            "mean_finite_d4b_szse": _safe_div(totals_int["finite_d4b_szse"], len(verified_rows)),
            "mean_raw_prior_members": _safe_div(totals_int["raw_prior_members"], len(verified_rows)),
            "mean_elig_prior_members": _safe_div(totals_int["elig_prior_members"], len(verified_rows)),
            "mean_tradable_rank_pool": _safe_div(totals_int["tradable_rank_pool"], len(verified_rows)),
            "mean_roster_n_all_days": _safe_div(rn, len(verified_rows)),
            "mean_roster_n_active_days": _safe_div(rn, len(active_rows)),
            "membership_overlap": {
                "in_raw_prior_member": totals_int["in_raw_prior_member"],
                "in_raw_prior_member_rate": _safe_div(totals_int["in_raw_prior_member"], rn),
                "in_elig_prior_member": totals_int["in_elig_prior_member"],
                "in_elig_prior_member_rate": _safe_div(totals_int["in_elig_prior_member"], rn),
                "in_tradable_rank": totals_int["in_tradable_rank"],
                "in_tradable_rank_rate": _safe_div(totals_int["in_tradable_rank"], rn),
            },
            "inventory_waterfall": {
                "no_old_non_member": totals_int["no_old_non_member"],
                "no_old_prior_member": totals_int["no_old_prior_member"],
                "old_missing_factor": totals_int["old_missing_factor"],
                "old_repair_blocked": totals_int["old_repair_blocked"],
                "old_reduce_exhausted": totals_int["old_reduce_exhausted"],
                "old_net_odd_lot_only": totals_int["old_net_odd_lot_only"],
                "old_net_sellable_lot": totals_int["old_net_sellable_lot"],
                "has_actual_old": totals_int["has_actual_old"],
                "has_actual_old_rate": _safe_div(totals_int["has_actual_old"], rn),
                "net_old_gt0": totals_int["net_old_gt0"],
                "net_old_gt0_rate": _safe_div(totals_int["net_old_gt0"], rn),
                "net_old_lot_ge100": totals_int["old_net_sellable_lot"],
                "net_old_lot_ge100_rate": _safe_div(totals_int["old_net_sellable_lot"], rn),
            },
            "downstream_frictions": {
                "denominator_sellable_lot": totals_int["old_net_sellable_lot"],
                "lost_data_or_limit": totals_int["lost_data_or_limit"],
                "lost_depth_zero": totals_int["lost_depth_zero"],
                "lost_history_zero": totals_int["lost_history_zero"],
                "surviving_pre_cash": totals_int["surviving_pre_cash"],
                "surviving_pre_cash_of_roster": _safe_div(totals_int["surviving_pre_cash"], rn),
                "lost_cash_alloc_zero": totals_int["lost_cash_alloc_zero"],
                "submitted_active": totals_int["submitted_active"],
                "submitted_active_of_roster": _safe_div(totals_int["submitted_active"], rn),
                "marginal_depth_zero": totals_int["marginal_depth_zero"],
                "marginal_hist_zero": totals_int["marginal_hist_zero"],
                "marginal_depth_clips": totals_int["marginal_depth_clips"],
                "marginal_hist_clips": totals_int["marginal_hist_clips"],
            },
            "physical_shares": {
                "owned_raw_shares": totals_flt["owned_raw_shares"],
                "repair_blocked_shares": totals_flt["repair_blocked_shares"],
                "reduce_reserved_shares": totals_flt["reduce_reserved_shares"],
                "net_old_raw_shares": totals_flt["net_old_raw_shares"],
                "odd_lot_lost_shares": totals_flt["odd_lot_lost_shares"],
                "net_old_lots_shares": totals_flt["net_old_lots_shares"],
                "data_limit_lost_shares": totals_flt["data_limit_lost_shares"],
                "depth_lost_shares": totals_flt["depth_lost_shares"],
                "history_lost_shares": totals_flt["history_lost_shares"],
                "pre_cash_lots_shares": totals_flt["pre_cash_lots_shares"],
                "cash_alloc_lost_shares": totals_flt["cash_alloc_lost_shares"],
                "submitted_raw_shares": totals_flt["submitted_raw_shares"],
            },
            "notional_100k_reference": {
                "price_basis": "pre_decision_T_minus_1_reference_nominal_lots(100000/ref)",
                "demand_zero": totals_int["ref100k_demand_zero"],
                "pos_demand_stock_days": ref_pos,
                "pos_zero_old": totals_int["ref100k_pos_zero_old"],
                "pos_partial": totals_int["ref100k_pos_partial"],
                "pos_full": totals_int["ref100k_pos_full"],
                "pos_full_after_caps": totals_int["ref100k_pos_full_after_caps"],
                "pos_full_rate_of_pos_demand": _safe_div(totals_int["ref100k_pos_full"], ref_pos),
                "pos_full_after_caps_rate_of_pos_demand": _safe_div(
                    totals_int["ref100k_pos_full_after_caps"], ref_pos
                ),
                "pos_any_lot_rate_of_pos_demand": _safe_div(
                    totals_int["ref100k_pos_partial"] + totals_int["ref100k_pos_full"], ref_pos
                ),
                "target_yuan": totals_flt["ref100k_target_yuan"],
                "covered_yuan": totals_flt["ref100k_covered_yuan"],
                "notional_coverage_ratio": _safe_div(
                    totals_flt["ref100k_covered_yuan"], totals_flt["ref100k_target_yuan"]
                ),
                "owned_val_ref_yuan": totals_flt["owned_val_ref_yuan"],
                "net_old_raw_val_ref_yuan": totals_flt["net_old_raw_val_ref_yuan"],
                "net_old_lots_val_ref_yuan": totals_flt["net_old_lots_val_ref_yuan"],
            },
            "notional_100k_limit": {
                "price_basis": "pre_decision_limit_fee_inclusive_lots(100000/(max(limit_up,ref)+1e-6)/1.00009)",
                "demand_zero": totals_int["lim100k_demand_zero"],
                "pos_demand_stock_days": lim_pos,
                "pos_zero_old": totals_int["lim100k_pos_zero_old"],
                "pos_partial": totals_int["lim100k_pos_partial"],
                "pos_full": totals_int["lim100k_pos_full"],
                "pos_full_after_caps": totals_int["lim100k_pos_full_after_caps"],
                "pos_full_rate_of_pos_demand": _safe_div(totals_int["lim100k_pos_full"], lim_pos),
                "pos_full_after_caps_rate_of_pos_demand": _safe_div(
                    totals_int["lim100k_pos_full_after_caps"], lim_pos
                ),
                "target_yuan": totals_flt["lim100k_target_yuan"],
                "covered_yuan": totals_flt["lim100k_covered_yuan"],
                "notional_coverage_ratio": _safe_div(
                    totals_flt["lim100k_covered_yuan"], totals_flt["lim100k_target_yuan"]
                ),
                "net_old_lots_val_lim_yuan": totals_flt["net_old_lots_val_lim_yuan"],
            },
            "prefund_account_allocation": {
                "demand_zero": totals_int["alloc_demand_zero"],
                "pos_demand_stock_days": alloc_pos,
                "pos_zero_old": totals_int["alloc_pos_zero_old"],
                "pos_partial": totals_int["alloc_pos_partial"],
                "pos_full_by_old": totals_int["alloc_pos_full_by_old"],
                "pos_full_by_submitted": totals_int["alloc_pos_full_by_submitted"],
                "pos_full_by_old_rate_of_pos_demand": _safe_div(
                    totals_int["alloc_pos_full_by_old"], alloc_pos
                ),
                "pos_full_by_submitted_rate_of_pos_demand": _safe_div(
                    totals_int["alloc_pos_full_by_submitted"], alloc_pos
                ),
                "target_yuan": totals_flt["alloc_target_yuan"],
                "covered_by_old_yuan": totals_flt["alloc_covered_by_old_yuan"],
                "submitted_yuan": totals_flt["alloc_submitted_yuan"],
                "old_coverage_ratio": _safe_div(
                    totals_flt["alloc_covered_by_old_yuan"], totals_flt["alloc_target_yuan"]
                ),
                "submitted_coverage_ratio": _safe_div(
                    totals_flt["alloc_submitted_yuan"], totals_flt["alloc_target_yuan"]
                ),
            },
            "unique_stocks": uniq,
            "daily_distributions_active_days": {
                "has_actual_old_rate": daily_dist(lambda r: _safe_div(r["has_actual_old"], r["roster_n"])),
                "net_old_lot_rate": daily_dist(lambda r: _safe_div(r["old_net_sellable_lot"], r["roster_n"])),
                "ref100k_full_rate_of_pos_demand": daily_dist(
                    lambda r: _safe_div(r["ref100k_pos_full"], r["roster_n"] - r["ref100k_demand_zero"])
                ),
                "lim100k_full_rate_of_pos_demand": daily_dist(
                    lambda r: _safe_div(r["lim100k_pos_full"], r["roster_n"] - r["lim100k_demand_zero"])
                ),
                "alloc_full_by_old_rate_of_pos_demand": daily_dist(
                    lambda r: _safe_div(
                        r["alloc_pos_full_by_old"], r["roster_n"] - r["alloc_demand_zero"]
                    )
                ),
            },
        }

    return {
        "phase": phase,
        "daily_rows_checked": total_rows,
        "unverified_roster_rows": unverified_rows,
        "accounts": {arm: dict(rosters) for arm, rosters in summaries.items()},
    }


def run_report(root: Path, work: Path, phase: str, out_json: Path) -> dict[str, object]:
    calendar = (work / "calendar.txt").read_text(encoding="ascii").split()
    require(len(calendar) == 308 and calendar[0] == "2024-07-01" and calendar[-1] == CUTOFF, "calendar")
    if phase == "pilot":
        calendar = calendar[:24]
    baseline_shas = verify_baseline_shas(root, phase)
    inv_check = verify_independent_opening_inventory(root, calendar, work=work)
    agg = aggregate_holdings(root, calendar, phase)
    extra_shas = {}
    for fname in ("daily.csv.holdings_daily.csv", "daily.csv.holdings_check.csv", "daily.csv.holdings_unique.json"):
        p = root / fname
        extra_shas[fname] = sha(p)
    result = {
        "schema": "holdings_audit_report_v1",
        "phase": phase,
        "days": len(calendar),
        "baseline_prefund_sha256": baseline_shas,
        "holdings_artifact_sha256": extra_shas,
        "independent_inventory_check": inv_check,
        "holdings": agg,
    }
    out_json.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "phase": phase,
                "baseline_exact_match": True,
                "checked_account_days": inv_check["checked_account_days"],
                "max_sum_opening_old_adj_diff": inv_check["max_sum_opening_old_adj_diff"],
                "daily_rows_checked": agg["daily_rows_checked"],
            }
        ),
        flush=True,
    )
    return result


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("work", type=Path)
    p.add_argument("phase", choices=("pilot", "full"))
    p.add_argument("out_json", type=Path)
    args = p.parse_args()
    run_report(args.root, args.work, args.phase, args.out_json)


if __name__ == "__main__":
    main()
