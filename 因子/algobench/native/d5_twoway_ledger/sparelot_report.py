"""[sparelot] v14 独立账簿审计、A原账逐位复现、B-A主检与C-A/B-C对照、松余额四项拆解、v11压力及匿名逐日表。"""
from collections import defaultdict
import csv
from itertools import zip_longest
import json
from pathlib import Path
from statistics import fmean
import sys

from cashfive_report import audit_orders_lots_ticks, strip_private
from exitcapacity_report import (
    contrast_stats,
    max_drawdown_from_returns,
    series_stats,
    slice_masks,
)
from flowaccount_report import verify_baseline_shas
from sparelot_grid import CAP, SPARELOT_ARMS, configs as sl_configs
from tickstress_report import BUY_FEE, SELL_FEE
from verify import key, nums, read, require, sha

ARM_NAMES = tuple(a[0] for a in SPARELOT_ARMS)
ARM_SHORT = {
    "priority2_5_c3": "A",
    "spareB_tail_c3": "B",
    "spareC_head_c3": "C",
}


def verify_armA_vs_prefund(sl_root, prefund_root):
    """核对 Arm A (priority2_5_c3) 在全部 6 份账簿文件上与原 prefund 逐行逐位一致。"""
    files = (
        "daily.csv",
        "daily.csv.d5.csv",
        "daily.csv.cash.csv",
        "daily.csv.sales.csv",
        "daily.csv.slots.csv",
        "daily.csv.orders.csv",
    )
    counts = {}
    for fname in files:
        def _iter_arm(path):
            with path.open("rt", encoding="utf-8", newline="") as f:
                header = next(f)
                yield header
                for line in f:
                    parts = line.split(",", 3)
                    if parts[1] == "priority2_5_c3" and int(float(parts[2])) == CAP:
                        yield line
        n = 0
        for a_line, b_line in zip_longest(_iter_arm(sl_root / fname), _iter_arm(prefund_root / fname)):
            require(a_line == b_line, f"Arm A vs prefund mismatch in {fname} row {n}")
            n += 1
        counts[fname] = n - 1
    return counts


def verify_pilot_prefix(full_root, pilot_root):
    stop = json.loads((pilot_root / "d5a-metrics.json").read_bytes())["audit"]["max_trade_date"].encode()
    matched = {}
    for p in sorted(pilot_root.glob("daily.csv*")):
        with p.open("rb") as a, (full_root / p.name).open("rb") as b:
            require(next(a) == next(b), f"prefix schema mismatch {p.name}")
            n = 0
            for x, y in zip_longest(a, (line for line in b if line[:10] <= stop)):
                require(x == y, f"pilot prefix mismatch {p.name} row {n}")
                n += 1
            matched[p.name] = n
    require(len(matched) == 7, f"expected 7 prefix ledger files (incl. spare.csv), got {len(matched)}")
    return matched


def load_daily_slots_spare(root):
    audit = json.loads((root / "d5a-metrics.json").read_bytes())["audit"]
    rows = {}
    for r in read(root / "daily.csv"):
        k = key(r)
        require(k not in rows, "duplicate daily key")
        rows[k] = nums(r)
    for r in read(root / "daily.csv.d5.csv"):
        rows[key(r)].update(nums(r))

    expected = {(r[0], r[1]) for r in sl_configs()}
    require(audit["accounts"] == 3 and {(arm, cap) for _, arm, cap in rows} == expected, "sparelot 3-account grid")

    spare = {}
    for r in read(root / "daily.csv.spare.csv"):
        spare[key(r)] = {c: (v if c in ("date", "arm") else float(v)) for c, v in r.items()}
    require(spare.keys() == rows.keys(), "spare.csv key coverage")

    slots = defaultdict(dict)
    for r in read(root / "daily.csv.slots.csv"):
        g = slots[key(r)]
        i = int(r["id"])
        require(i not in g, "duplicate slot")
        g[i] = tuple(float(r[c]) for c in ("head", "blocked", "submitted", "capacity", "allocation", "spent"))

    accounts = defaultdict(list)
    for (date, arm, cap), r in rows.items():
        acc = accounts[arm]
        prev = acc[-1]["nav"] if acc else float(cap)
        sp = spare[date, arm, cap]
        r["prev_nav"] = prev
        r["ret"] = r["nav"] / prev - 1.0
        r["net"] = r["ret"] - r["index2000"]
        r["ex"] = r["net"] - r["future_basis"] / prev
        r["net_bp"] = r["net"] * 1e4
        r["ex_bp"] = r["ex"] * 1e4
        r["direct_bp"] = r["positive_direct"] / prev * 1e4
        r["carry_bp"] = r["buy_carry"] / prev * 1e4
        r["t0_bp"] = r["direct_bp"] + r["carry_bp"]
        r["base_alpha_bp"] = (r["base_pnl"] / prev - (1.0 - r["opening_cash"] / prev) * r["index2000"]) * 1e4
        r["cash_drag_bp"] = -(r["opening_cash"] / prev) * r["index2000"] * 1e4
        r["im_net_bp"] = r["future_pnl"] / prev * 1e4
        r["im_beta_bp"] = r["future_beta"] / prev * 1e4
        r["im_basis_bp"] = r["future_basis"] / prev * 1e4
        r["opening_cash_ratio"] = r["opening_cash"] / prev
        r["cost_yuan"] = r["entry_buy"] * BUY_FEE + r["exit_sell"] * SELL_FEE
        r["spare"] = sp

        wf = r["base_alpha_bp"] + r["direct_bp"] + r["carry_bp"] + r["cash_drag_bp"] + r["im_net_bp"] - r["net_bp"]
        wf_ex = r["base_alpha_bp"] + r["direct_bp"] + r["carry_bp"] + r["cash_drag_bp"] + r["im_beta_bp"] - r["ex_bp"]
        require(abs(wf) < 1e-8 and abs(wf_ex) < 1e-8, f"waterfall error on {(date, arm)}")

        # Budget & slack conservation checks
        require(abs(sp["budget"] - r["buy_budget"]) < 1e-6, f"spare budget mismatch {(date, arm)}")
        parts_slack = sp["head_cap_slack"] + sp["head_round_slack"] + sp["tail_cap_slack"] + sp["tail_round_slack"]
        require(abs(parts_slack - sp["total_slack"]) < 1e-4, f"4-way slack conservation {(date, arm)}")
        require(
            abs((sp["orig_active_reserved"] + sp["added_reserved_yuan"] + sp["remaining_slack"]) - sp["budget"]) < 1e-4,
            f"reallocation conservation {(date, arm)}",
        )
        require(sp["final_active_reserved"] <= sp["budget"] + 1e-5, f"active reserved exceeds budget {(date, arm)}")

        g = slots[date, arm, cap]
        require(len(g) == r["selected_top"], "slot count")
        alloc_sum = sum(v[4] for v in g.values())
        if arm == "priority2_5_c3":
            require(abs(alloc_sum - r["buy_budget"]) < 1e-6, "Arm A alloc sum")
        else:
            require(abs(alloc_sum - sp["final_active_reserved"]) < 1e-4 and alloc_sum <= r["buy_budget"] + 1e-5, "Arm B/C alloc sum")
        require(abs(sum(v[5] for v in g.values()) - r["buy_spent"]) < 1e-6, "spent sum")
        require(sum(v[5] > 0 for v in g.values()) == r["traded_top"], "traded_top sum")
        r["slots_map"] = g
        for tag, flag in (("head", 1), ("tail", 0)):
            part = [v for v in g.values() if v[0] == flag]
            r[f"{tag}_orders"] = sum(1 for v in part if v[2] > 0)
            r[f"{tag}_fills"] = sum(1 for v in part if v[5] > 0)
            r[f"{tag}_paid"] = sum(v[5] for v in part)
        acc.append(r)

    return accounts, audit


def compute_head_tail_drift(accounts, lot_summaries):
    a_rows = accounts["priority2_5_c3"]
    out = {}
    for arm in ("spareB_tail_c3", "spareC_head_c3"):
        x_rows = accounts[arm]
        lost_h = added_h = lost_t = added_t = h_changed_days = t_changed_days = 0
        h_abs_paid = t_abs_paid = 0.0
        for x, a in zip(x_rows, a_rows):
            require(set(x["slots_map"].keys()) == set(a["slots_map"].keys()), "same candidate universe")
            fx = {i for i, v in x["slots_map"].items() if v[5] > 0}
            fa = {i for i, v in a["slots_map"].items() if v[5] > 0}
            h = {i for i, v in a["slots_map"].items() if v[0] == 1}
            t = {i for i, v in a["slots_map"].items() if v[0] == 0}
            lost_h += len((fa - fx) & h)
            added_h += len((fx - fa) & h)
            lost_t += len((fa - fx) & t)
            added_t += len((fx - fa) & t)
            dh = sum(abs(x["slots_map"][i][5] - a["slots_map"][i][5]) for i in h)
            dt = sum(abs(x["slots_map"][i][5] - a["slots_map"][i][5]) for i in t)
            h_abs_paid += dh
            t_abs_paid += dt
            if dh > 1e-4:
                h_changed_days += 1
            if dt > 1e-4:
                t_changed_days += 1
        pids_x = lot_summaries[arm]["all"]["_pids"]
        pids_a = lot_summaries["priority2_5_c3"]["all"]["_pids"]
        out[f"{arm}_vs_A"] = {
            "head_lost_fills": lost_h,
            "head_added_fills": added_h,
            "head_paid_changed_days": h_changed_days,
            "head_abs_paid_delta_yuan_sum": h_abs_paid,
            "head_pnl_0_diff_yuan": lot_summaries[arm]["head"]["pnl_0_yuan"] - lot_summaries["priority2_5_c3"]["head"]["pnl_0_yuan"],
            "tail_lost_fills": lost_t,
            "tail_added_fills": added_t,
            "tail_paid_changed_days": t_changed_days,
            "tail_abs_paid_delta_yuan_sum": t_abs_paid,
            "tail_pnl_0_diff_yuan": lot_summaries[arm]["tail"]["pnl_0_yuan"] - lot_summaries["priority2_5_c3"]["tail"]["pnl_0_yuan"],
            "distinct_stocks": len(pids_x),
            "baseline_distinct_stocks": len(pids_a),
            "net_added_distinct_stocks": len(pids_x) - len(pids_a),
            "new_stocks_not_in_A": len(pids_x - pids_a),
            "stocks_only_in_A": len(pids_a - pids_x),
        }
    return out


def build_report(sl_root, work_ro, prefund_root, mode, out_json, out_csv=None, pilot_root=None):
    accounts, audit = load_daily_slots_spare(sl_root)
    dates = [r["date"] for r in accounts["priority2_5_c3"]]
    n = len(dates)
    require((mode == "pilot" and n == 24) or (mode == "full" and n == 308), f"mode/sessions {mode} {n}")

    prefund_shas = verify_baseline_shas(prefund_root, mode)
    parity_a = verify_armA_vs_prefund(sl_root, prefund_root)
    prefix_parity = verify_pilot_prefix(sl_root, pilot_root) if (mode == "full" and pilot_root is not None) else None
    order_tick_audit, lot_summaries = audit_orders_lots_ticks(sl_root, accounts, work_ro, dates)
    masks = slice_masks(dates)

    profiles = {}
    for arm in ARM_NAMES:
        arr = accounts[arm]
        by_slice = {}
        for sname, m in masks.items():
            sub = [r for r, ok in zip(arr, m) if ok]
            sdates = [r["date"] for r in sub]
            mdd_nav, cum_nav = max_drawdown_from_returns([r["ret"] for r in sub])
            mdd_ex, cum_ex = max_drawdown_from_returns([r["ex"] for r in sub])
            mdd_net, cum_net = max_drawdown_from_returns([r["net"] for r in sub])
            by_slice[sname] = {
                "sessions": len(sub),
                "ex": series_stats([r["ex_bp"] for r in sub], sdates),
                "net": series_stats([r["net_bp"] for r in sub], sdates),
                "ret_daily_bp_mean": fmean(r["ret"] * 1e4 for r in sub),
                "cum_nav_return": cum_nav,
                "nav_max_drawdown": mdd_nav,
                "cum_ex_excess": cum_ex,
                "ex_max_drawdown": mdd_ex,
                "cum_net_excess": cum_net,
                "net_max_drawdown": mdd_net,
                "components_bp_mean": {
                    "t0_direct": fmean(r["direct_bp"] for r in sub),
                    "t0_carry": fmean(r["carry_bp"] for r in sub),
                    "t0_total": fmean(r["t0_bp"] for r in sub),
                    "base_alpha": fmean(r["base_alpha_bp"] for r in sub),
                    "cash_drag": fmean(r["cash_drag_bp"] for r in sub),
                    "im_beta": fmean(r["im_beta_bp"] for r in sub),
                    "im_basis": fmean(r["im_basis_bp"] for r in sub),
                    "im_net": fmean(r["im_net_bp"] for r in sub),
                },
                "future_contracts_mean": fmean(r["future_contracts"] for r in sub),
                "opening_cash_ratio_mean": fmean(r["opening_cash_ratio"] for r in sub),
                "entry_buy_yuan_sum": sum(r["entry_buy"] for r in sub),
                "exit_sell_yuan_sum": sum(r["exit_sell"] for r in sub),
                "matched_long_yuan_sum": sum(r["matched_long"] for r in sub),
                "head_paid_yuan_sum": sum(r["head_paid"] for r in sub),
                "tail_paid_yuan_sum": sum(r["tail_paid"] for r in sub),
                "head_orders_sum": int(sum(r["head_orders"] for r in sub)),
                "head_fills_sum": int(sum(r["head_fills"] for r in sub)),
                "tail_orders_sum": int(sum(r["tail_orders"] for r in sub)),
                "tail_fills_sum": int(sum(r["tail_fills"] for r in sub)),
                "cost_yuan_sum": sum(r["cost_yuan"] for r in sub),
                "impact_yuan_sum": sum(r["impact"] for r in sub),
                "t0_tick1_fee_bp_mean": fmean(r["t0_tick1_fee_bp"] for r in sub),
                "t0_tick1_fee_yuan_sum": sum(r["t0_tick1_fee_yuan"] for r in sub),
                "t0_bp1_fee_bp_mean": fmean(r["t0_bp1_fee_bp"] for r in sub),
                "spare_budget_summary": {
                    "budget_yuan_sum": sum(r["spare"]["budget"] for r in sub),
                    "orig_active_reserved_yuan_sum": sum(r["spare"]["orig_active_reserved"] for r in sub),
                    "orig_head_reserved_yuan_sum": sum(r["spare"]["orig_head_reserved"] for r in sub),
                    "orig_tail_reserved_yuan_sum": sum(r["spare"]["orig_tail_reserved"] for r in sub),
                    "total_slack_yuan_sum": sum(r["spare"]["total_slack"] for r in sub),
                    "head_cap_slack_yuan_sum": sum(r["spare"]["head_cap_slack"] for r in sub),
                    "head_round_slack_yuan_sum": sum(r["spare"]["head_round_slack"] for r in sub),
                    "tail_cap_slack_yuan_sum": sum(r["spare"]["tail_cap_slack"] for r in sub),
                    "tail_round_slack_yuan_sum": sum(r["spare"]["tail_round_slack"] for r in sub),
                    "added_reserved_yuan_sum": sum(r["spare"]["added_reserved_yuan"] for r in sub),
                    "remaining_slack_yuan_sum": sum(r["spare"]["remaining_slack"] for r in sub),
                    "final_active_reserved_yuan_sum": sum(r["spare"]["final_active_reserved"] for r in sub),
                    "added_lots_sum": int(sum(r["spare"]["added_lots"] for r in sub)),
                    "added_slots_sum": int(sum(r["spare"]["added_slots"] for r in sub)),
                    "new_slots_from_zero_sum": int(sum(r["spare"]["new_slots_from_zero"] for r in sub)),
                    "active_reallocation_days": sum(1 for r in sub if r["spare"]["added_lots"] > 0),
                },
            }
        profiles[arm] = {
            "by_slice": by_slice,
            "full_lot_breadth": strip_private(lot_summaries[arm]),
        }

    comp_cols = (
        ("t0_direct", "direct_bp"),
        ("t0_carry", "carry_bp"),
        ("t0_total", "t0_bp"),
        ("base_alpha", "base_alpha_bp"),
        ("cash_drag", "cash_drag_bp"),
        ("im_beta", "im_beta_bp"),
        ("im_basis", "im_basis_bp"),
        ("im_net", "im_net_bp"),
        ("future_contracts", "future_contracts"),
    )
    pair_defs = {
        "primary_B_minus_A": ("spareB_tail_c3", "priority2_5_c3"),
        "aux_C_minus_A": ("spareC_head_c3", "priority2_5_c3"),
        "aux_B_minus_C": ("spareB_tail_c3", "spareC_head_c3"),
    }
    contrasts = {}
    for cname, (left_arm, right_arm) in pair_defs.items():
        contrasts[cname] = {}
        for sname, m in masks.items():
            idxs = [i for i, ok in enumerate(m) if ok]
            sdates = [dates[i] for i in idxs]
            ex0, net0, t1d, b1d = [], [], [], []
            cd = {k: [] for k, _ in comp_cols}
            for i in idxs:
                la, ra = accounts[left_arm][i], accounts[right_arm][i]
                ex0.append(la["ex_bp"] - ra["ex_bp"])
                net0.append(la["net_bp"] - ra["net_bp"])
                t1d.append(la["t0_tick1_fee_bp"] - ra["t0_tick1_fee_bp"])
                b1d.append(la["t0_bp1_fee_bp"] - ra["t0_bp1_fee_bp"])
                for ck, col in comp_cols:
                    cd[ck].append(la[col] - ra[col])
            card = contrast_stats(ex0, net0, t1d, b1d, cd, sdates)
            card["actual_entry_buy_diff_yuan_sum"] = sum(accounts[left_arm][i]["entry_buy"] - accounts[right_arm][i]["entry_buy"] for i in idxs)
            card["actual_head_paid_diff_yuan_sum"] = sum(accounts[left_arm][i]["head_paid"] - accounts[right_arm][i]["head_paid"] for i in idxs)
            card["actual_tail_paid_diff_yuan_sum"] = sum(accounts[left_arm][i]["tail_paid"] - accounts[right_arm][i]["tail_paid"] for i in idxs)
            card["planned_reserved_diff_yuan_sum"] = sum(
                accounts[left_arm][i]["spare"]["final_active_reserved"] - accounts[right_arm][i]["spare"]["final_active_reserved"]
                for i in idxs
            )
            contrasts[cname][sname] = card

    drift = compute_head_tail_drift(accounts, lot_summaries)

    csv_sha = None
    if out_csv is not None:
        out_csv_path = Path(out_csv)
        fieldnames = [
            "date", "month", "day_idx",
            "in_first_154", "in_second_154", "in_dev_ex20_ex924", "in_eval_248", "in_old_last60",
            "index2000_bp",
        ]
        for arm in ARM_NAMES:
            s = ARM_SHORT[arm]
            fieldnames.extend([
                f"{s}_prev_nav", f"{s}_nav", f"{s}_ex_bp", f"{s}_net_bp",
                f"{s}_t0_direct_bp", f"{s}_t0_carry_bp", f"{s}_base_alpha_bp", f"{s}_cash_drag_bp",
                f"{s}_im_beta_bp", f"{s}_im_basis_bp", f"{s}_future_contracts",
                f"{s}_entry_buy", f"{s}_exit_sell", f"{s}_head_paid", f"{s}_tail_paid",
                f"{s}_head_fills", f"{s}_tail_fills", f"{s}_remaining_names",
                f"{s}_t0_tick1_fee_bp", f"{s}_t0_bp1_fee_bp",
                f"{s}_budget", f"{s}_orig_reserved", f"{s}_total_slack",
                f"{s}_head_cap_slack", f"{s}_head_round_slack", f"{s}_tail_cap_slack", f"{s}_tail_round_slack",
                f"{s}_added_lots", f"{s}_added_reserved", f"{s}_remaining_slack", f"{s}_final_reserved",
            ])
        fieldnames.extend([
            "BA_ex0_bp", "BA_ex0_5t_bp", "BA_ex1_0t_bp", "BA_ex1_0bp_bp", "BA_net0_bp",
            "CA_ex0_bp", "CA_ex0_5t_bp", "CA_ex1_0t_bp", "CA_ex1_0bp_bp", "CA_net0_bp",
            "BC_ex0_bp", "BC_ex0_5t_bp", "BC_ex1_0t_bp", "BC_ex1_0bp_bp", "BC_net0_bp",
        ])
        with out_csv_path.open("wt", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for i, d in enumerate(dates):
                row_out = {
                    "date": d, "month": d[:7], "day_idx": i,
                    "in_first_154": int(masks["first_154"][i]) if mode == "full" else 0,
                    "in_second_154": int(masks["second_154"][i]) if mode == "full" else 0,
                    "in_dev_ex20_ex924": int(masks["dev_ex20_ex924"][i]) if mode == "full" else 0,
                    "in_eval_248": int(masks["eval_248"][i]) if mode == "full" else 0,
                    "in_old_last60": int(masks["old_last60"][i]) if mode == "full" else 0,
                    "index2000_bp": accounts["priority2_5_c3"][i]["index2000"] * 1e4,
                }
                for arm in ARM_NAMES:
                    s = ARM_SHORT[arm]
                    r = accounts[arm][i]
                    sp = r["spare"]
                    row_out.update({
                        f"{s}_prev_nav": r["prev_nav"], f"{s}_nav": r["nav"],
                        f"{s}_ex_bp": r["ex_bp"], f"{s}_net_bp": r["net_bp"],
                        f"{s}_t0_direct_bp": r["direct_bp"], f"{s}_t0_carry_bp": r["carry_bp"],
                        f"{s}_base_alpha_bp": r["base_alpha_bp"], f"{s}_cash_drag_bp": r["cash_drag_bp"],
                        f"{s}_im_beta_bp": r["im_beta_bp"], f"{s}_im_basis_bp": r["im_basis_bp"],
                        f"{s}_future_contracts": r["future_contracts"],
                        f"{s}_entry_buy": r["entry_buy"], f"{s}_exit_sell": r["exit_sell"],
                        f"{s}_head_paid": r["head_paid"], f"{s}_tail_paid": r["tail_paid"],
                        f"{s}_head_fills": r["head_fills"], f"{s}_tail_fills": r["tail_fills"],
                        f"{s}_remaining_names": r["remaining_names"],
                        f"{s}_t0_tick1_fee_bp": r["t0_tick1_fee_bp"], f"{s}_t0_bp1_fee_bp": r["t0_bp1_fee_bp"],
                        f"{s}_budget": sp["budget"], f"{s}_orig_reserved": sp["orig_active_reserved"],
                        f"{s}_total_slack": sp["total_slack"],
                        f"{s}_head_cap_slack": sp["head_cap_slack"], f"{s}_head_round_slack": sp["head_round_slack"],
                        f"{s}_tail_cap_slack": sp["tail_cap_slack"], f"{s}_tail_round_slack": sp["tail_round_slack"],
                        f"{s}_added_lots": int(sp["added_lots"]), f"{s}_added_reserved": sp["added_reserved_yuan"],
                        f"{s}_remaining_slack": sp["remaining_slack"], f"{s}_final_reserved": sp["final_active_reserved"],
                    })
                a, b, c = accounts["priority2_5_c3"][i], accounts["spareB_tail_c3"][i], accounts["spareC_head_c3"][i]
                for tag, l, r in (("BA", b, a), ("CA", c, a), ("BC", b, c)):
                    exd = l["ex_bp"] - r["ex_bp"]
                    t1d = l["t0_tick1_fee_bp"] - r["t0_tick1_fee_bp"]
                    b1d = l["t0_bp1_fee_bp"] - r["t0_bp1_fee_bp"]
                    row_out[f"{tag}_ex0_bp"] = exd
                    row_out[f"{tag}_ex0_5t_bp"] = exd - 0.5 * t1d
                    row_out[f"{tag}_ex1_0t_bp"] = exd - t1d
                    row_out[f"{tag}_ex1_0bp_bp"] = exd - b1d
                    row_out[f"{tag}_net0_bp"] = l["net_bp"] - r["net_bp"]
                w.writerow(row_out)
        csv_sha = sha(out_csv_path)

    report = {
        "schema": "sparelot-v14-report",
        "mode": mode,
        "sessions": n,
        "capital_yuan": CAP,
        "target_cash_pct": 3,
        "stress_sensitivity_only": True,
        "no_claim_original_price_omitted_impact": True,
        "no_double_counting_existing_impact_or_fees": True,
        "verification": {
            "d5_independent_audit": audit,
            "prefund_shas_verified": prefund_shas,
            "parity_armA_vs_prefund_6files": parity_a,
            "pilot_prefix_parity_7files": prefix_parity,
            "orders_physical_share_and_price_audit": order_tick_audit,
        },
        "profiles": profiles,
        "contrasts": contrasts,
        "head_tail_drift": drift,
        "sparelot_daily_csv": Path(out_csv).name if out_csv else None,
        "sparelot_daily_csv_sha256": csv_sha,
    }
    Path(out_json).write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    if mode == "full":
        ba = contrasts["primary_B_minus_A"]["dev_308"]
        ca = contrasts["aux_C_minus_A"]["dev_308"]
        bc = contrasts["aux_B_minus_C"]["dev_308"]
        print(json.dumps({
            "mode": mode,
            "sessions": n,
            "price_anomalies": order_tick_audit["price_anomalies"],
            "unattributable_events": order_tick_audit["unattributable_events"],
            "dev308_BA_ex0_bp": round(ba["ex_0tick"]["mean_bp"], 4),
            "dev308_BA_ex1t_bp": round(ba["ex_1_0tick"]["mean_bp"], 4),
            "dev308_CA_ex0_bp": round(ca["ex_0tick"]["mean_bp"], 4),
            "dev308_CA_ex1t_bp": round(ca["ex_1_0tick"]["mean_bp"], 4),
            "dev308_BC_ex0_bp": round(bc["ex_0tick"]["mean_bp"], 4),
            "csv_sha256": csv_sha,
        }, indent=2))
    else:
        print(json.dumps({"mode": mode, "sessions": n, "pilot_verified": True, "price_anomalies": order_tick_audit["price_anomalies"]}))


if __name__ == "__main__":
    sl_root = Path(sys.argv[1])
    work_ro = Path(sys.argv[2])
    prefund_root = Path(sys.argv[3])
    mode = sys.argv[4]
    out_json = Path(sys.argv[5])
    out_csv = Path(sys.argv[6]) if len(sys.argv) > 6 and sys.argv[6] != "-" else None
    pilot_root = Path(sys.argv[7]) if len(sys.argv) > 7 else None
    build_report(sl_root, work_ro, prefund_root, mode, out_json, out_csv, pilot_root)
