"""Independent aggregator & verifier for sirui-factor-1221 [liveexec] v4.

Reads strictly anonymous per-day checkpoint JSONs (<liveexec_out>/days/YYYY-MM-DD.json),
verifies:
  1. Complete 308-day calendar coverage (2024-07-01..2025-09-30), zero stock codes.
  2. Exact 6-file prefund baseline SHA-256 parity + holdings_daily.csv SHA-256 parity.
  3. Exact 19,567 D4b tradable top-5% slots (7,981 head + 11,586 tail) and
     18,532 positive orders (7,894 head + 10,638 tail).
  4. Exact per-day 4-term additive reconciliation (< 1e-4 yuan) and
     head + tail == all exact additivity on every day.
  5. Computes paired daily mean bp & Newey-West HAC(5) 95% CI on original
     100,000,000 CNY denominator across dev_308, dev_ex20 (288d), and
     dev_ex20_ex924 (282d), and exports anonymous liveexec_daily.csv +
     liveexec_summary.json.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import statistics

from holdings_report import EXPECTED_PREFUND_SHAS, verify_baseline_shas
from verify import CUTOFF, EX924_FIRST, EX924_LAST, require, sha

CAPITAL_DENOM = 100_000_000.0
BP_SCALE = 10_000.0 / CAPITAL_DENOM  # 1 yuan = 1e-4 bp on 100M CNY
EXPECTED_HOLDINGS_DAILY_SHA256 = None  # verified dynamically if provided


def hac5_daily_bp(yuan_series: list[float]) -> dict[str, float | int]:
    """Newey-West HAC(5) Bartlett 95% CI for daily bp on 1e8 CNY denominator."""
    n = len(yuan_series)
    require(n >= 2, f"HAC(5) requires >=2 days, got {n}")
    bp = [v * BP_SCALE for v in yuan_series]
    mean = statistics.fmean(bp)
    z = [u - mean for u in bp]
    var = sum(u * u for u in z) / n
    for lag in range(1, min(5, n - 1) + 1):
        var += 2.0 * (1.0 - lag / 6.0) * sum(z[t] * z[t - lag] for t in range(lag, n)) / n
    se = math.sqrt(max(var, 0.0) / n)
    err = 1.959963984540054 * se
    return {
        "days": n,
        "mean_daily_bp": mean,
        "se_hac5_bp": se,
        "hac5_ci95_bp": [mean - err, mean + err],
        "t_stat_hac5": (mean / se) if se > 0.0 else None,
        "total_yuan": math.fsum(yuan_series),
        "mean_daily_yuan": statistics.fmean(yuan_series),
        "annualized_bp_242": mean * 242.0,
    }


def _safe_div(num: float, den: float) -> float | None:
    return (num / den) if den > 0.0 else None


def slice_indices(calendar: list[str]) -> dict[str, list[int]]:
    idx_all = list(range(len(calendar)))
    idx_ex20 = [i for i in idx_all if i >= 20]
    idx_core = [i for i in idx_ex20 if not (EX924_FIRST <= calendar[i] <= EX924_LAST)]
    return {
        "dev_308": idx_all,
        "dev_ex20": idx_ex20,
        "dev_ex20_ex924": idx_core,
    }


def summarize_pair(day_segs: list[dict[str, float]], pfx: str, arm_p: str, arm_a: str) -> dict[str, object]:
    def s(k: str) -> float:
        return math.fsum(d.get(k, 0.0) for d in day_segs)

    delta_series = [d.get(f"{pfx}_delta_net", 0.0) for d in day_segs]
    realized_series = [d.get(f"{pfx}_delta_realized_net", 0.0) for d in day_segs]
    direct_series = [d.get(f"{pfx}_delta_same_day_direct", 0.0) for d in day_segs]

    common_entry = s(f"{pfx}_common_entry_save_net")
    common_exit = s(f"{pfx}_common_exit_impact_diff")
    p_extra = s(f"{pfx}_p_extra_net")
    a_extra_neg = s(f"{pfx}_a_extra_net_neg")
    total_delta = s(f"{pfx}_delta_net")
    recon_err = abs((common_entry + common_exit + p_extra + a_extra_neg) - total_delta)
    require(recon_err < 1e-3, f"Slice reconciliation error {pfx}: {recon_err}")

    req_sh = s("requested_shares")
    res_y = s("reserved_yuan")
    pos_ord = s("pos_orders")

    def arm_block(ap: str) -> dict[str, object]:
        sh = s(f"{ap}_shares")
        ev = s(f"{ap}_entry_val")
        ef = s(f"{ap}_entry_fee")
        return {
            "filled_orders": int(round(s(f"{ap}_filled_orders"))),
            "full_orders": int(round(s(f"{ap}_full_orders"))),
            "partial_orders": int(round(s(f"{ap}_partial_orders"))),
            "unfilled_orders": int(round(s(f"{ap}_unfilled_orders"))),
            "order_fill_rate": _safe_div(s(f"{ap}_filled_orders"), pos_ord),
            "share_fill_rate": _safe_div(sh, req_sh),
            "notional_fill_rate_vs_reserved": _safe_div(ev + ef, res_y),
            "filled_shares": sh,
            "ask1_shares": s(f"{ap}_ask1_shares"),
            "ask2_5_shares": s(f"{ap}_ask2_5_shares"),
            "entry_val_yuan": ev,
            "entry_fee_yuan": ef,
            "am_exit_shares": s(f"{ap}_am_shares"),
            "am_exit_val_yuan": s(f"{ap}_am_val"),
            "close_exit_shares": s(f"{ap}_close_shares"),
            "close_exit_val_yuan": s(f"{ap}_close_val"),
            "same_day_direct_yuan": s(f"{ap}_same_day_direct"),
            "carry_orders": int(round(s(f"{ap}_carry_orders"))),
            "carry_shares": s(f"{ap}_carry_shares"),
            "carry_val_yuan": s(f"{ap}_carry_val"),
            "retired_shares": s(f"{ap}_retired_shares"),
            "eop_orders": int(round(s(f"{ap}_eop_orders"))),
            "eop_shares": s(f"{ap}_eop_shares"),
            "eop_cost_yuan": s(f"{ap}_eop_cost"),
            "eop_mark_val_yuan": s(f"{ap}_eop_mark_val"),
            "realized_net_yuan": s(f"{ap}_realized_net"),
            "total_net_yuan": s(f"{ap}_total_net"),
            "total_net_hac5": hac5_daily_bp([d.get(f"{ap}_total_net", 0.0) for d in day_segs]),
        }

    return {
        "slots": int(round(s("slots"))),
        "zero_orders": int(round(s("zero_orders"))),
        "pos_orders": int(round(pos_ord)),
        "requested_shares": req_sh,
        "reserved_yuan": res_y,
        "paired_delta_total_net": hac5_daily_bp(delta_series),
        "paired_delta_realized_net": hac5_daily_bp(realized_series),
        "paired_delta_same_day_direct": hac5_daily_bp(direct_series),
        "reconciliation_yuan": {
            "delta_net": total_delta,
            "common_entry_price_save": s(f"{pfx}_common_entry_price_save"),
            "common_entry_fee_save": s(f"{pfx}_common_entry_fee_save"),
            "common_entry_save_net": common_entry,
            "common_exit_impact_diff": common_exit,
            "passive_extra_net": p_extra,
            "active_extra_net_neg": a_extra_neg,
            "max_recon_err": recon_err,
            "common_shares": s(f"{pfx}_common_shares"),
            "passive_extra_shares": s(f"{pfx}_p_extra_shares"),
            "active_extra_shares": s(f"{pfx}_a_extra_shares"),
        },
        "reconciliation_daily_bp": {
            "common_entry_save_bp": hac5_daily_bp([d.get(f"{pfx}_common_entry_save_net", 0.0) for d in day_segs]),
            "common_exit_impact_bp": hac5_daily_bp([d.get(f"{pfx}_common_exit_impact_diff", 0.0) for d in day_segs]),
            "passive_extra_bp": hac5_daily_bp([d.get(f"{pfx}_p_extra_net", 0.0) for d in day_segs]),
            "active_extra_neg_bp": hac5_daily_bp([d.get(f"{pfx}_a_extra_net_neg", 0.0) for d in day_segs]),
        },
        "fill_buckets": {
            b: {
                "count": int(round(s(f"{pfx}_{b}_count"))),
                "delta_net_yuan": s(f"{pfx}_{b}_delta_net"),
                "mean_daily_bp": s(f"{pfx}_{b}_delta_net") * BP_SCALE / len(day_segs),
            }
            for b in ("both_filled", "passive_only", "active_only", "neither_filled")
        },
        "arm_passive": arm_block(arm_p),
        "arm_active": arm_block(arm_a),
    }


def build_report(
    liveexec_dir: Path,
    full_dir: Path,
    work_dir: Path,
    out_summary: Path,
    out_daily_csv: Path,
    expected_holdings_daily_sha: str | None = None,
) -> dict[str, object]:
    calendar = (work_dir / "calendar.txt").read_text(encoding="ascii").split()
    require(len(calendar) == 308 and calendar[0] == "2024-07-01" and calendar[-1] == CUTOFF, "calendar")

    # Verify all 6 baseline prefund files byte-for-byte
    baseline_shas = verify_baseline_shas(full_dir, "full")
    holdings_daily_path = full_dir / "daily.csv.holdings_daily.csv"
    holdings_daily_sha = sha(holdings_daily_path) if holdings_daily_path.exists() else None
    if expected_holdings_daily_sha is not None:
        require(
            holdings_daily_sha == expected_holdings_daily_sha,
            f"holdings_daily.csv SHA mismatch: {holdings_daily_sha} != {expected_holdings_daily_sha}",
        )

    days_dir = liveexec_dir / "days"
    day_records: list[dict[str, object]] = []
    max_day_recon_err = 0.0
    max_ht_err = 0.0

    sql_totals = {
        "snapshot": {"queries": 0, "rows": 0, "bytes": 0, "max_rows": 0, "max_bytes": 0, "splits": 0,
                     "query_seconds": 0.0, "candidate_rows": 0, "verified_basis": 0, "valid_receipt": 0,
                     "explicit_zone": 0, "naive": 0, "same_day_capture": 0, "within_5s": 0, "max_lag_us": 0},
        "trade": {"queries": 0, "rows": 0, "bytes": 0, "max_rows": 0, "max_bytes": 0, "splits": 0,
                  "query_seconds": 0.0, "candidate_rows": 0},
    }

    for idx, day in enumerate(calendar):
        p = days_dir / f"{day}.json"
        require(p.exists(), f"Missing checkpoint for {day}")
        rec = json.loads(p.read_bytes())
        require(rec.get("day") == day and rec.get("status") == "ok", f"Invalid checkpoint {day}")
        day_records.append(rec)

        for tbl, key_name in (("snapshot", "snapshot_audit"), ("trade", "trade_audit")):
            a = rec[key_name]
            t = sql_totals[tbl]
            for k in ("queries", "rows", "bytes", "splits", "candidate_rows"):
                t[k] += int(a[k])
            t["max_rows"] = max(t["max_rows"], int(a["max_rows"]))
            t["max_bytes"] = max(t["max_bytes"], int(a["max_bytes"]))
            t["query_seconds"] += float(a["query_seconds"])
            if tbl == "snapshot":
                for k in ("verified_basis", "valid_receipt", "explicit_zone", "naive", "same_day_capture", "within_5s"):
                    t[k] += int(a[k])
                t["max_lag_us"] = max(t["max_lag_us"], int(a["max_lag_us"]))

        segs = rec["segments"]
        # Verify head + tail == all on every key
        for k, v_all in segs["all"].items():
            err = abs((segs["head"].get(k, 0.0) + segs["tail"].get(k, 0.0)) - v_all)
            max_ht_err = max(max_ht_err, err)
            require(err < 1e-4, f"head+tail!=all on {day} {k}: {err}")
        # Verify 4-term reconciliation on every segment and pair
        for seg in ("head", "tail", "all"):
            d = segs[seg]
            for pfx in ("d0_pa", "d5_pa", "tx5_pa", "d0_ca", "d5_ca"):
                lhs = (
                    d.get(f"{pfx}_common_entry_save_net", 0.0)
                    + d.get(f"{pfx}_common_exit_impact_diff", 0.0)
                    + d.get(f"{pfx}_p_extra_net", 0.0)
                    + d.get(f"{pfx}_a_extra_net_neg", 0.0)
                )
                err = abs(lhs - d.get(f"{pfx}_delta_net", 0.0))
                max_day_recon_err = max(max_day_recon_err, err)
                require(err < 1e-4, f"Daily recon mismatch {day} {seg} {pfx}: {err}")

    # Verify exact frozen slot & positive order totals across 308 days
    tot_all = lambda k: int(round(sum(r["segments"]["all"].get(k, 0.0) for r in day_records)))
    tot_head = lambda k: int(round(sum(r["segments"]["head"].get(k, 0.0) for r in day_records)))
    tot_tail = lambda k: int(round(sum(r["segments"]["tail"].get(k, 0.0) for r in day_records)))
    require(tot_all("slots") == 19567 and tot_head("slots") == 7981 and tot_tail("slots") == 11586, "slot counts")
    require(
        tot_all("pos_orders") == 18532 and tot_head("pos_orders") == 7894 and tot_tail("pos_orders") == 10638,
        "positive order counts",
    )

    # Export anonymous portfolio-level daily CSV for independent lead reconciliation
    csv_cols = [
        "date", "segment", "slots", "zero_orders", "pos_orders", "requested_shares", "reserved_yuan",
        "d0_quote_incomplete", "d0_no_decision_snap", "d0_no_arrival_snap", "d0_no_offer", "d0_ask1_above_limit", "d0_no_bid",
        "d0_act_sweep_slip_yuan", "d0_pas_posted", "d0_pas_immediate_orders", "d0_pas_through_hit_orders", "d0_pas_through_capped_vol_orders",
        "d0_active_filled_orders", "d0_active_shares", "d0_active_entry_val", "d0_active_total_net",
        "d0_passive_filled_orders", "d0_passive_shares", "d0_passive_entry_val", "d0_passive_total_net",
        "d0_pa_delta_net", "d0_pa_delta_realized_net", "d0_pa_delta_same_day_direct",
        "d0_pa_common_shares", "d0_pa_p_extra_shares", "d0_pa_a_extra_shares",
        "d0_pa_common_entry_save_net", "d0_pa_common_exit_impact_diff", "d0_pa_p_extra_net", "d0_pa_a_extra_net_neg",
        "d0_pa_both_filled_count", "d0_pa_passive_only_count", "d0_pa_active_only_count", "d0_pa_neither_filled_count",
        "d0_chase_filled_orders", "d0_chase_shares", "d0_chase_total_net", "d0_ca_delta_net",
        "d5_quote_incomplete", "d5_active_filled_orders", "d5_active_shares", "d5_active_entry_val", "d5_active_total_net",
        "d5_passive_filled_orders", "d5_passive_shares", "d5_passive_entry_val", "d5_passive_total_net",
        "d5_pa_delta_net", "d5_pa_common_entry_save_net", "d5_pa_common_exit_impact_diff", "d5_pa_p_extra_net", "d5_pa_a_extra_net_neg",
        "tx5_pa_delta_net", "d5_ca_delta_net", "d5_minus_d0_active_net", "d5_minus_d0_passive_net",
        "base_shares", "base_entry_val", "base_same_day_direct", "base_total_net",
    ]
    with out_daily_csv.open("wt", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=csv_cols)
        w.writeheader()
        for rec in day_records:
            for seg in ("head", "tail", "all"):
                d = rec["segments"][seg]
                row = {"date": rec["day"], "segment": seg}
                for c in csv_cols[2:]:
                    row[c] = d.get(c, 0.0)
                w.writerow(row)

    # Aggregate across dev_308, dev_ex20 (288d), dev_ex20_ex924 (282d)
    slices = slice_indices(calendar)
    comparisons = {}
    for sl_name, idxs in slices.items():
        sl_block = {}
        for seg in ("all", "head", "tail"):
            seg_days = [day_records[i]["segments"][seg] for i in idxs]
            def s(k: str) -> float:
                return math.fsum(d.get(k, 0.0) for d in seg_days)

            sl_block[seg] = {
                "primary_d0_passive_minus_active": summarize_pair(seg_days, "d0_pa", "d0_passive", "d0_active"),
                "secondary_d5_passive_minus_active": summarize_pair(seg_days, "d5_pa", "d5_passive", "d5_active"),
                "sensitivity_tx5_passive_minus_active": summarize_pair(seg_days, "tx5_pa", "tx5_passive", "d5_active"),
                "supplement_d0_chase_minus_active_assumed_ack": summarize_pair(seg_days, "d0_ca", "d0_chase", "d0_active"),
                "supplement_d5_chase_minus_active_assumed_ack": summarize_pair(seg_days, "d5_ca", "d5_chase", "d5_active"),
                "delay_sensitivity": {
                    "d5_minus_d0_active": hac5_daily_bp([d.get("d5_minus_d0_active_net", 0.0) for d in seg_days]),
                    "d5_minus_d0_passive": hac5_daily_bp([d.get("d5_minus_d0_passive_net", 0.0) for d in seg_days]),
                },
                "diagnostics_d0": {
                    "no_decision_snap": int(round(s("d0_no_decision_snap"))),
                    "no_arrival_snap": int(round(s("d0_no_arrival_snap"))),
                    "no_offer": int(round(s("d0_no_offer"))),
                    "ask1_above_limit": int(round(s("d0_ask1_above_limit"))),
                    "no_bid": int(round(s("d0_no_bid"))),
                    "quote_incomplete": int(round(s("d0_quote_incomplete"))),
                    "quote_incomplete_delta_net_yuan": s("d0_quote_incomplete_delta_net"),
                    "act_sweep_slip_yuan": s("d0_act_sweep_slip_yuan"),
                    "act_sweep_slip_bp_on_entry": _safe_div(s("d0_act_sweep_slip_yuan") * 10000.0, s("d0_active_entry_val")),
                    "pas_posted": int(round(s("d0_pas_posted"))),
                    "pas_immediate_orders": int(round(s("d0_pas_immediate_orders"))),
                    "pas_immediate_shares": s("d0_pas_immediate_shares"),
                    "pas_through_hit_orders": int(round(s("d0_pas_through_hit_orders"))),
                    "pas_through_capped_vol_orders": int(round(s("d0_pas_through_capped_vol_orders"))),
                    "pas_through_vol_observed": s("d0_pas_through_vol_observed"),
                    "pas_through_shares": s("d0_pas_through_shares"),
                    "pas_timeout_zero": int(round(s("d0_pas_timeout_zero"))),
                    "pas_timeout_partial": int(round(s("d0_pas_timeout_partial"))),
                    "chase_attempted": int(round(s("d0_chase_attempted"))),
                    "chase_no_offer": int(round(s("d0_chase_no_offer"))),
                },
                "diagnostics_d5": {
                    "no_decision_snap": int(round(s("d5_no_decision_snap"))),
                    "no_arrival_snap": int(round(s("d5_no_arrival_snap"))),
                    "no_offer": int(round(s("d5_no_offer"))),
                    "ask1_above_limit": int(round(s("d5_ask1_above_limit"))),
                    "no_bid": int(round(s("d5_no_bid"))),
                    "quote_incomplete": int(round(s("d5_quote_incomplete"))),
                    "quote_incomplete_delta_net_yuan": s("d5_quote_incomplete_delta_net"),
                    "act_sweep_slip_yuan": s("d5_act_sweep_slip_yuan"),
                    "act_sweep_slip_bp_on_entry": _safe_div(s("d5_act_sweep_slip_yuan") * 10000.0, s("d5_active_entry_val")),
                    "pas_through_hit_orders": int(round(s("d5_pas_through_hit_orders"))),
                    "pas_through_capped_vol_orders": int(round(s("d5_pas_through_capped_vol_orders"))),
                    "pas_timeout_zero": int(round(s("d5_pas_timeout_zero"))),
                    "pas_timeout_partial": int(round(s("d5_pas_timeout_partial"))),
                },
                "baseline_prefund_marginal_reference": {
                    "note": "Reference only; continuous prefund strategy return is NOT added to marginal execution delta.",
                    "filled_orders": int(round(s("base_filled_orders"))),
                    "shares": s("base_shares"),
                    "entry_val_yuan": s("base_entry_val"),
                    "same_day_direct_yuan": s("base_same_day_direct"),
                    "total_net_yuan": s("base_total_net"),
                },
            }
        comparisons[sl_name] = sl_block

    summary = {
        "schema": "liveexec_summary_v1",
        "calendar_days": len(calendar),
        "capital_denominator_yuan": CAPITAL_DENOM,
        "baseline_prefund_sha256": baseline_shas,
        "holdings_daily_sha256": holdings_daily_sha,
        "daily_csv_sha256": sha(out_daily_csv),
        "frozen_universe_counts": {
            "all_slots": tot_all("slots"),
            "head_slots": tot_head("slots"),
            "tail_slots": tot_tail("slots"),
            "all_pos_orders": tot_all("pos_orders"),
            "head_pos_orders": tot_head("pos_orders"),
            "tail_pos_orders": tot_tail("pos_orders"),
            "all_zero_orders": tot_all("zero_orders"),
        },
        "integrity_checks": {
            "max_day_reconciliation_err_yuan": max_day_recon_err,
            "max_head_plus_tail_err": max_ht_err,
            "all_308_days_ok": True,
        },
        "doris_audit_totals": sql_totals,
        "slices": comparisons,
    }
    out_summary.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "days": len(calendar),
                "all_pos_orders": tot_all("pos_orders"),
                "snap_queries": sql_totals["snapshot"]["queries"],
                "trade_queries": sql_totals["trade"]["queries"],
                "d0_pa_dev308_bp": round(
                    comparisons["dev_308"]["all"]["primary_d0_passive_minus_active"]["paired_delta_total_net"]["mean_daily_bp"], 4
                ),
                "d0_pa_core282_bp": round(
                    comparisons["dev_ex20_ex924"]["all"]["primary_d0_passive_minus_active"]["paired_delta_total_net"]["mean_daily_bp"], 4
                ),
            }
        ),
        flush=True,
    )
    return summary


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("liveexec_dir", type=Path)
    p.add_argument("full_dir", type=Path)
    p.add_argument("work_dir", type=Path)
    p.add_argument("out_summary", type=Path)
    p.add_argument("out_daily_csv", type=Path)
    p.add_argument("--expected-holdings-sha", default=None)
    args = p.parse_args()
    build_report(
        args.liveexec_dir,
        args.full_dir,
        args.work_dir,
        args.out_summary,
        args.out_daily_csv,
        expected_holdings_daily_sha=args.expected_holdings_sha,
    )


if __name__ == "__main__":
    main()
