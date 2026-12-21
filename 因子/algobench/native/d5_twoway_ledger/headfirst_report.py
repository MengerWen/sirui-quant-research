"""[headfirst] v15 独立账簿审计、equal_2与v14 C逐位复现、同隔夜E/C差异审计、F-E主检及E-eq2/F-C/C-E辅助对照、v11压力与匿名日表。"""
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
from headfirst_grid import CAP, HEADFIRST_ARMS, configs as hf_configs
from tickstress_report import BUY_FEE, SELL_FEE
from verify import key, nums, read, require, sha

ARM_NAMES = tuple(a[0] for a in HEADFIRST_ARMS)
ARM_SHORT = {
    "equal_2_c3": "eq2",
    "spareC_head_c3": "C",
    "headfirstE_eq2_c3": "E",
    "headfirstF_p5_c3": "F",
}


def verify_references_6files(hf_root, prefund_root, sparelot_root):
    """核对 equal_2_c3（对照 prefund）与 spareC_head_c3（对照 v14 sparelot）在全部 6 份账簿上逐行逐位一致。"""
    checks = [
        ("equal_2_c3", prefund_root),
        ("spareC_head_c3", sparelot_root),
    ]
    files = (
        "daily.csv",
        "daily.csv.d5.csv",
        "daily.csv.cash.csv",
        "daily.csv.sales.csv",
        "daily.csv.slots.csv",
        "daily.csv.orders.csv",
    )
    out = {}
    for arm_name, ref_root in checks:
        counts = {}
        for fname in files:
            def _iter_arm(path):
                with path.open("rt", encoding="utf-8", newline="") as f:
                    header = next(f)
                    yield header
                    for line in f:
                        parts = line.split(",", 3)
                        if parts[1] == arm_name and int(float(parts[2])) == CAP:
                            yield line
            n = 0
            for a_line, b_line in zip_longest(_iter_arm(hf_root / fname), _iter_arm(ref_root / fname)):
                require(a_line == b_line, f"{arm_name} parity mismatch in {fname} row {n}")
                n += 1
            counts[fname] = n - 1
        out[arm_name] = counts
    return out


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
    require(len(matched) == 7, f"expected 7 prefix ledger files (incl. headfirst.csv), got {len(matched)}")
    return matched


def load_daily_slots_hf(root):
    audit = json.loads((root / "d5a-metrics.json").read_bytes())["audit"]
    rows = {}
    for r in read(root / "daily.csv"):
        k = key(r)
        require(k not in rows, "duplicate daily key")
        rows[k] = nums(r)
    for r in read(root / "daily.csv.d5.csv"):
        rows[key(r)].update(nums(r))

    expected = {(r[0], r[1]) for r in hf_configs()}
    require(audit["accounts"] == 4 and {(arm, cap) for _, arm, cap in rows} == expected, "headfirst 4-account grid")

    hf_tel = {}
    for r in read(root / "daily.csv.headfirst.csv"):
        hf_tel[key(r)] = {c: (v if c in ("date", "arm") else float(v)) for c, v in r.items()}
    require(hf_tel.keys() == rows.keys(), "headfirst.csv key coverage")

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
        hf = hf_tel[date, arm, cap]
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
        r["hf"] = hf

        wf = r["base_alpha_bp"] + r["direct_bp"] + r["carry_bp"] + r["cash_drag_bp"] + r["im_net_bp"] - r["net_bp"]
        wf_ex = r["base_alpha_bp"] + r["direct_bp"] + r["carry_bp"] + r["cash_drag_bp"] + r["im_beta_bp"] - r["ex_bp"]
        require(abs(wf) < 1e-8 and abs(wf_ex) < 1e-8, f"waterfall error on {(date, arm)}")

        require(abs(hf["budget"] - r["buy_budget"]) < 1e-6, f"budget mismatch {(date, arm)}")
        require(
            abs((hf["final_head_reserved"] + hf["final_tail_reserved"]) - hf["final_active_reserved"]) < 1e-4,
            f"head+tail reserved mismatch {(date, arm)}",
        )
        require(
            abs((hf["final_active_reserved"] + hf["remaining_slack"]) - hf["budget"]) < 1e-4,
            f"active+rem mismatch {(date, arm)}",
        )
        require(hf["final_active_reserved"] <= hf["budget"] + 1e-5, f"over-reserved {(date, arm)}")

        g = slots[date, arm, cap]
        require(len(g) == r["selected_top"], "slot count")
        alloc_sum = sum(v[4] for v in g.values())
        if arm == "equal_2_c3":
            require(abs(alloc_sum - r["buy_budget"]) < 1e-6, "equal_2 alloc sum")
        else:
            require(abs(alloc_sum - hf["final_active_reserved"]) < 1e-4 and alloc_sum <= r["buy_budget"] + 1e-5, f"{arm} alloc sum")
        require(abs(sum(v[5] for v in g.values()) - r["buy_spent"]) < 1e-6, "spent sum")
        require(sum(v[5] > 0 for v in g.values()) == r["traded_top"], "traded_top sum")
        r["slots_map"] = g
        for tag, flag in (("head", 1), ("tail", 0)):
            part = [v for v in g.values() if v[0] == flag]
            r[f"{tag}_orders"] = sum(1 for v in part if v[2] > 0)
            r[f"{tag}_fills"] = sum(1 for v in part if v[5] > 0)
            r[f"{tag}_paid_fee_incl"] = sum(v[5] for v in part)
        acc.append(r)

    return accounts, audit


def compute_head_drift_and_evsc(accounts, lot_summaries):
    e_rows = accounts["headfirstE_eq2_c3"]
    f_rows = accounts["headfirstF_p5_c3"]
    c_rows = accounts["spareC_head_c3"]
    eq_rows = accounts["equal_2_c3"]

    def _cmp_head(left_rows, right_rows, left_arm, right_arm):
        lost = added = changed_days = 0
        abs_paid_delta = 0.0
        for x, y in zip(left_rows, right_rows):
            fx = {i for i, v in x["slots_map"].items() if v[5] > 0}
            fy = {i for i, v in y["slots_map"].items() if v[5] > 0}
            h = {i for i, v in y["slots_map"].items() if v[0] == 1}
            lost += len((fy - fx) & h)
            added += len((fx - fy) & h)
            d_day = sum(abs(x["slots_map"][i][5] - y["slots_map"][i][5]) for i in h)
            abs_paid_delta += d_day
            if d_day > 1e-4:
                changed_days += 1
        return {
            "head_lost_fills": lost,
            "head_added_fills": added,
            "head_paid_changed_days": changed_days,
            "head_abs_paid_delta_fee_incl_yuan": abs_paid_delta,
            "left_head_pnl_0_yuan": lot_summaries[left_arm]["head"]["pnl_0_yuan"],
            "right_head_pnl_0_yuan": lot_summaries[right_arm]["head"]["pnl_0_yuan"],
            "head_pnl_0_diff_yuan": lot_summaries[left_arm]["head"]["pnl_0_yuan"] - lot_summaries[right_arm]["head"]["pnl_0_yuan"],
        }

    # Same-overnight E vs C head audit recorded by C++ freeze_opening on EVERY day of Arm E
    diff_days = []
    tot_diff_slots = 0
    tot_abs_raw = 0.0
    tot_abs_res = 0.0
    n_buf_lt_hcap = 0
    for r in e_rows:
        hf = r["hf"]
        if int(hf["buffer_lt_head_cap"]) == 1:
            n_buf_lt_hcap += 1
        ds = int(hf["e_vs_c_diff_slots"])
        if ds > 0:
            diff_days.append({
                "date": r["date"],
                "diff_slots": ds,
                "abs_raw_diff": hf["e_vs_c_abs_raw_diff"],
                "abs_res_diff_fee_incl_yuan": hf["e_vs_c_abs_res_diff"],
                "buffer_lt_head_cap": bool(int(hf["buffer_lt_head_cap"])),
            })
            tot_diff_slots += ds
            tot_abs_raw += hf["e_vs_c_abs_raw_diff"]
            tot_abs_res += hf["e_vs_c_abs_res_diff"]

    # Check if E and C degenerate to identical continuous paths? NO (C trades tail, E does not!).
    f_pids = lot_summaries["headfirstF_p5_c3"]["all"]["_pids"]
    e_pids = lot_summaries["headfirstE_eq2_c3"]["all"]["_pids"]
    c_pids = lot_summaries["spareC_head_c3"]["all"]["_pids"]
    eq_pids = lot_summaries["equal_2_c3"]["all"]["_pids"]

    return {
        "same_overnight_E_vs_v14C_head_audit": {
            "sessions_checked": len(e_rows),
            "buffer_lt_head_cap_days": n_buf_lt_hcap,
            "buffer_ge_head_cap_days": len(e_rows) - n_buf_lt_hcap,
            "days_with_any_head_diff": len(diff_days),
            "total_diff_slots": tot_diff_slots,
            "total_abs_raw_diff": tot_abs_raw,
            "total_abs_reserved_diff_fee_incl_yuan": tot_abs_res,
            "exact_same_overnight_head_equivalence": len(diff_days) == 0,
            "mechanism_explanation": (
                "When buffer >= head_cap, head_budget = head_cap allows Arm E to saturate all head slots to 100% potential "
                "(same as v14 Arm C; C's extra tail slack cannot enter already-saturated head). "
                "When buffer < head_cap, priority2_5 allocates 0 to tail so tail_slack = 0 and C's total slack equals E's head slack. "
                "Thus same-overnight E head == v14 C head, while continuous accounts diverge because C trades the 2%-5% tail whereas E stays head-only."
            ),
            "diff_day_details": diff_days[:20],
        },
        "continuous_head_drift": {
            "F_vs_E_head_drift": _cmp_head(f_rows, e_rows, "headfirstF_p5_c3", "headfirstE_eq2_c3"),
            "C_vs_E_head_drift": _cmp_head(c_rows, e_rows, "spareC_head_c3", "headfirstE_eq2_c3"),
            "F_vs_C_head_drift": _cmp_head(f_rows, c_rows, "headfirstF_p5_c3", "spareC_head_c3"),
            "E_vs_eq2_head_change": _cmp_head(e_rows, eq_rows, "headfirstE_eq2_c3", "equal_2_c3"),
        },
        "distinct_stock_coverage": {
            "equal_2_c3": len(eq_pids),
            "E": len(e_pids),
            "C": len(c_pids),
            "F": len(f_pids),
            "F_minus_E_net_added_distinct": len(f_pids) - len(e_pids),
            "F_never_filled_by_E": len(f_pids - e_pids),
            "C_never_filled_by_E": len(c_pids - e_pids),
            "F_never_filled_by_C": len(f_pids - c_pids),
        },
    }


def build_report(hf_root, work_ro, prefund_root, sparelot_root, mode, out_json, out_csv=None, pilot_root=None):
    accounts, audit = load_daily_slots_hf(hf_root)
    dates = [r["date"] for r in accounts["headfirstE_eq2_c3"]]
    n = len(dates)
    require((mode == "pilot" and n == 24) or (mode == "full" and n == 308), f"mode/sessions {mode} {n}")

    prefund_shas = verify_baseline_shas(prefund_root, mode)
    ref_parity = verify_references_6files(hf_root, prefund_root, sparelot_root)
    prefix_parity = verify_pilot_prefix(hf_root, pilot_root) if (mode == "full" and pilot_root is not None) else None
    order_tick_audit, lot_summaries = audit_orders_lots_ticks(hf_root, accounts, work_ro, dates)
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
                "entry_buy_ex_fee_yuan_sum": sum(r["entry_buy"] for r in sub),
                "exit_sell_ex_fee_yuan_sum": sum(r["exit_sell"] for r in sub),
                "buy_spent_fee_incl_yuan_sum": sum(r["buy_spent"] for r in sub),
                "head_paid_fee_incl_yuan_sum": sum(r["head_paid_fee_incl"] for r in sub),
                "tail_paid_fee_incl_yuan_sum": sum(r["tail_paid_fee_incl"] for r in sub),
                "head_orders_sum": int(sum(r["head_orders"] for r in sub)),
                "head_fills_sum": int(sum(r["head_fills"] for r in sub)),
                "tail_orders_sum": int(sum(r["tail_orders"] for r in sub)),
                "tail_fills_sum": int(sum(r["tail_fills"] for r in sub)),
                "cost_yuan_sum": sum(r["cost_yuan"] for r in sub),
                "impact_yuan_sum": sum(r["impact"] for r in sub),
                "t0_tick1_fee_bp_mean": fmean(r["t0_tick1_fee_bp"] for r in sub),
                "t0_tick1_fee_yuan_sum": sum(r["t0_tick1_fee_yuan"] for r in sub),
                "t0_bp1_fee_bp_mean": fmean(r["t0_bp1_fee_bp"] for r in sub),
                "budget_and_reservation_fee_incl": {
                    "buffer_yuan_sum": sum(r["hf"]["buffer_yuan"] for r in sub),
                    "budget_yuan_sum": sum(r["hf"]["budget"] for r in sub),
                    "head_cap_yuan_sum": sum(r["hf"]["head_cap_yuan"] for r in sub),
                    "orig_active_reserved_yuan_sum": sum(r["hf"]["orig_active_reserved"] for r in sub),
                    "final_head_reserved_yuan_sum": sum(r["hf"]["final_head_reserved"] for r in sub),
                    "final_tail_reserved_yuan_sum": sum(r["hf"]["final_tail_reserved"] for r in sub),
                    "final_active_reserved_yuan_sum": sum(r["hf"]["final_active_reserved"] for r in sub),
                    "remaining_budget_slack_yuan_sum": sum(r["hf"]["remaining_slack"] for r in sub),
                    "unused_buffer_after_reserve_yuan_sum": sum(r["hf"]["buffer_yuan"] - r["hf"]["final_active_reserved"] for r in sub),
                    "unused_buffer_after_spent_yuan_sum": sum(r["hf"]["buffer_yuan"] - r["buy_spent"] for r in sub),
                    "head_added_lots_sum": int(sum(r["hf"]["head_added_lots"] for r in sub)),
                    "head_added_reserved_yuan_sum": sum(r["hf"]["head_added_reserved_yuan"] for r in sub),
                    "tail_budget_yuan_sum": sum(r["hf"]["tail_budget_yuan"] for r in sub),
                    "tail_init_reserved_yuan_sum": sum(r["hf"]["tail_init_reserved_yuan"] for r in sub),
                    "tail_added_lots_sum": int(sum(r["hf"]["tail_added_lots"] for r in sub)),
                    "tail_added_reserved_yuan_sum": sum(r["hf"]["tail_added_reserved_yuan"] for r in sub),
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
        "primary_F_minus_E": ("headfirstF_p5_c3", "headfirstE_eq2_c3"),
        "aux_E_minus_eq2": ("headfirstE_eq2_c3", "equal_2_c3"),
        "aux_F_minus_C": ("headfirstF_p5_c3", "spareC_head_c3"),
        "aux_C_minus_E": ("spareC_head_c3", "headfirstE_eq2_c3"),
        "aux_F_minus_eq2": ("headfirstF_p5_c3", "equal_2_c3"),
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
            card["planned_reserved_diff_fee_incl_yuan_sum"] = sum(
                accounts[left_arm][i]["hf"]["final_active_reserved"] - accounts[right_arm][i]["hf"]["final_active_reserved"]
                for i in idxs
            )
            card["actual_entry_buy_diff_ex_fee_yuan_sum"] = sum(
                accounts[left_arm][i]["entry_buy"] - accounts[right_arm][i]["entry_buy"] for i in idxs
            )
            card["actual_buy_spent_diff_fee_incl_yuan_sum"] = sum(
                accounts[left_arm][i]["buy_spent"] - accounts[right_arm][i]["buy_spent"] for i in idxs
            )
            card["actual_head_paid_diff_fee_incl_yuan_sum"] = sum(
                accounts[left_arm][i]["head_paid_fee_incl"] - accounts[right_arm][i]["head_paid_fee_incl"] for i in idxs
            )
            card["actual_tail_paid_diff_fee_incl_yuan_sum"] = sum(
                accounts[left_arm][i]["tail_paid_fee_incl"] - accounts[right_arm][i]["tail_paid_fee_incl"] for i in idxs
            )
            contrasts[cname][sname] = card

    drift_evsc = compute_head_drift_and_evsc(accounts, lot_summaries)

    csv_sha = None
    if out_csv is not None:
        out_csv_path = Path(out_csv)
        fieldnames = [
            "date", "month", "day_idx",
            "in_first_154", "in_second_154", "in_dev_ex20_ex924", "in_eval_248", "in_old_last60",
            "index2000_bp", "E_vs_C_same_state_diff_slots", "E_buffer_lt_head_cap",
        ]
        for arm in ARM_NAMES:
            s = ARM_SHORT[arm]
            fieldnames.extend([
                f"{s}_prev_nav", f"{s}_nav", f"{s}_ex_bp", f"{s}_net_bp",
                f"{s}_t0_direct_bp", f"{s}_t0_carry_bp", f"{s}_base_alpha_bp", f"{s}_cash_drag_bp",
                f"{s}_im_beta_bp", f"{s}_im_basis_bp", f"{s}_future_contracts",
                f"{s}_buffer_fee_incl", f"{s}_budget_fee_incl",
                f"{s}_head_reserved_fee_incl", f"{s}_tail_reserved_fee_incl", f"{s}_remaining_slack_fee_incl",
                f"{s}_entry_buy_ex_fee", f"{s}_buy_spent_fee_incl",
                f"{s}_head_paid_fee_incl", f"{s}_tail_paid_fee_incl",
                f"{s}_head_fills", f"{s}_tail_fills", f"{s}_remaining_names",
                f"{s}_t0_tick1_fee_bp", f"{s}_t0_bp1_fee_bp",
            ])
        for tag in ("FE", "E_eq2", "FC", "CE"):
            fieldnames.extend([f"{tag}_ex0_bp", f"{tag}_ex0_5t_bp", f"{tag}_ex1_0t_bp", f"{tag}_ex1_0bp_bp", f"{tag}_net0_bp"])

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
                    "index2000_bp": accounts["headfirstE_eq2_c3"][i]["index2000"] * 1e4,
                    "E_vs_C_same_state_diff_slots": int(accounts["headfirstE_eq2_c3"][i]["hf"]["e_vs_c_diff_slots"]),
                    "E_buffer_lt_head_cap": int(accounts["headfirstE_eq2_c3"][i]["hf"]["buffer_lt_head_cap"]),
                }
                for arm in ARM_NAMES:
                    s = ARM_SHORT[arm]
                    r = accounts[arm][i]
                    hf = r["hf"]
                    row_out.update({
                        f"{s}_prev_nav": r["prev_nav"], f"{s}_nav": r["nav"],
                        f"{s}_ex_bp": r["ex_bp"], f"{s}_net_bp": r["net_bp"],
                        f"{s}_t0_direct_bp": r["direct_bp"], f"{s}_t0_carry_bp": r["carry_bp"],
                        f"{s}_base_alpha_bp": r["base_alpha_bp"], f"{s}_cash_drag_bp": r["cash_drag_bp"],
                        f"{s}_im_beta_bp": r["im_beta_bp"], f"{s}_im_basis_bp": r["im_basis_bp"],
                        f"{s}_future_contracts": r["future_contracts"],
                        f"{s}_buffer_fee_incl": hf["buffer_yuan"], f"{s}_budget_fee_incl": hf["budget"],
                        f"{s}_head_reserved_fee_incl": hf["final_head_reserved"],
                        f"{s}_tail_reserved_fee_incl": hf["final_tail_reserved"],
                        f"{s}_remaining_slack_fee_incl": hf["remaining_slack"],
                        f"{s}_entry_buy_ex_fee": r["entry_buy"], f"{s}_buy_spent_fee_incl": r["buy_spent"],
                        f"{s}_head_paid_fee_incl": r["head_paid_fee_incl"], f"{s}_tail_paid_fee_incl": r["tail_paid_fee_incl"],
                        f"{s}_head_fills": r["head_fills"], f"{s}_tail_fills": r["tail_fills"],
                        f"{s}_remaining_names": r["remaining_names"],
                        f"{s}_t0_tick1_fee_bp": r["t0_tick1_fee_bp"], f"{s}_t0_bp1_fee_bp": r["t0_bp1_fee_bp"],
                    })
                eq2, cc, ee, ff = (accounts[a][i] for a in ARM_NAMES)
                for tag, l, r in (("FE", ff, ee), ("E_eq2", ee, eq2), ("FC", ff, cc), ("CE", cc, ee)):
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
        "schema": "headfirst-v15-report",
        "mode": mode,
        "sessions": n,
        "capital_yuan": CAP,
        "target_cash_pct": 3,
        "fee_labeling_convention": {
            "fee_incl_fields": "buffer, budget, reserved, remaining_slack, buy_spent, head_paid, tail_paid include buy_fee=0.00009 (含买费 0.9bp)",
            "ex_fee_fields": "entry_buy, exit_sell are pure trade notional excluding exchange fees (不含费成交额)",
        },
        "stress_sensitivity_only": True,
        "no_claim_original_price_omitted_impact": True,
        "no_double_counting_existing_impact_or_fees": True,
        "verification": {
            "d5_independent_audit": audit,
            "prefund_shas_verified": prefund_shas,
            "parity_eq2_and_v14C_6files": ref_parity,
            "pilot_prefix_parity_7files": prefix_parity,
            "orders_physical_share_and_price_audit": order_tick_audit,
        },
        "profiles": profiles,
        "contrasts": contrasts,
        "head_drift_and_evsc": drift_evsc,
        "headfirst_daily_csv": Path(out_csv).name if out_csv else None,
        "headfirst_daily_csv_sha256": csv_sha,
    }
    Path(out_json).write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    if mode == "full":
        fe = contrasts["primary_F_minus_E"]["dev_308"]
        eeq = contrasts["aux_E_minus_eq2"]["dev_308"]
        fc = contrasts["aux_F_minus_C"]["dev_308"]
        ce = contrasts["aux_C_minus_E"]["dev_308"]
        evsc = drift_evsc["same_overnight_E_vs_v14C_head_audit"]
        print(json.dumps({
            "mode": mode,
            "sessions": n,
            "price_anomalies": order_tick_audit["price_anomalies"],
            "unattributable_events": order_tick_audit["unattributable_events"],
            "same_overnight_E_vs_C_diff_days": evsc["days_with_any_head_diff"],
            "dev308_FE_ex0_bp": round(fe["ex_0tick"]["mean_bp"], 4),
            "dev308_FE_ex1t_bp": round(fe["ex_1_0tick"]["mean_bp"], 4),
            "dev308_E_eq2_ex0_bp": round(eeq["ex_0tick"]["mean_bp"], 4),
            "dev308_E_eq2_ex1t_bp": round(eeq["ex_1_0tick"]["mean_bp"], 4),
            "dev308_FC_ex0_bp": round(fc["ex_0tick"]["mean_bp"], 4),
            "dev308_CE_ex0_bp": round(ce["ex_0tick"]["mean_bp"], 4),
            "csv_sha256": csv_sha,
        }, indent=2))
    else:
        print(json.dumps({"mode": mode, "sessions": n, "pilot_verified": True, "price_anomalies": order_tick_audit["price_anomalies"]}))


if __name__ == "__main__":
    hf_root = Path(sys.argv[1])
    work_ro = Path(sys.argv[2])
    prefund_root = Path(sys.argv[3])
    sparelot_root = Path(sys.argv[4])
    mode = sys.argv[5]
    out_json = Path(sys.argv[6])
    out_csv = Path(sys.argv[7]) if len(sys.argv) > 7 and sys.argv[7] != "-" else None
    pilot_root = Path(sys.argv[8]) if len(sys.argv) > 8 else None
    build_report(hf_root, work_ro, prefund_root, sparelot_root, mode, out_json, out_csv, pilot_root)
