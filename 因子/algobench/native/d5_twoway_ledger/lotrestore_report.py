"""[lotrestore] v18 新臂 P2 非头部建仓整手恢复完整审计、v17 R2/E2 验签与八文件复现、逐日同态恒等式与剩余资金原因拆解、双口径压力及匿名日表。"""
import csv
from itertools import zip_longest
import json
from pathlib import Path
from statistics import fmean
import sys

from cashfive_report import strip_private
from exitcapacity_report import (
    max_drawdown_from_returns,
    series_stats,
    slice_masks,
)
from headcash_report import (
    audit_selected_arms_orders_lots_ticks,
    load_selected_arms,
    summarize_head_constraint,
    verify_arm_parity,
    verify_sha_map,
)
from lotrestore_grid import CAP
from reservefirst_report import compute_dual_stress_contrast, load_rf_telemetry
from tickstress_report import read_projection_factors_and_limits
from verify import key, read, require, sha

ALL_3_ARMS = (
    "headfirstE_eq2_c2",
    "reservefirstR2_eq2_c2",
    "lotrestoreP2_eq2_c2",
)

ARM_SHORT = {
    "headfirstE_eq2_c2": "E2",
    "reservefirstR2_eq2_c2": "R2",
    "lotrestoreP2_eq2_c2": "P2",
}

EXPECTED_RESERVEFIRST_SHAS = {
    "pilot": {
        "daily.csv": "382f368f8539db7104a5fc6c812e3d2162a7a844ff1db301e79a4f187c516dac",
        "daily.csv.cash.csv": "c513ef7eb61b8d2451cd1163b844612f7c90abbdacc5b9a7b5458c4940cb3347",
        "daily.csv.d5.csv": "5114f531e2c0b212fdc048299497220ed9c073e469b08fd92ff7992a284f5ea3",
        "daily.csv.headfirst.csv": "e2a0cb454b4c814fe9057a57072105159ff403da7a7e3ccc23485c7063cff71b",
        "daily.csv.orders.csv": "157ca0fc75d8cba3fbc7f5399b1e576ae732a922de7bbe7f05a80e5e60fc6f5d",
        "daily.csv.reservefirst.csv": "efbe3b7fb63b06ee12bc4705a172eb37757ad1e295727ca4c10f6f8b2703f44c",
        "daily.csv.sales.csv": "5146316373c3c7c1236b7372bbd150de4036059e3c818eabdc05f3fd981f37ca",
        "daily.csv.slots.csv": "8c3aca02e4f498c1f682f664bb27df5b41eb547f05341db90d3a7ee5f45818eb",
    },
    "full": {
        "daily.csv": "e0d59a2454bf01243dba463c976485ec4601227ccae4a324d4a3679fd4dae2b3",
        "daily.csv.cash.csv": "920906ce6d6b0870cf70e879cafb0e03a650dea24acf8ab7206f78e6e33b68b1",
        "daily.csv.d5.csv": "55b42bc9aa0583f225e63e1be2ac3b8feb3fec32daa2779c851329d61d824a26",
        "daily.csv.headfirst.csv": "d0e008589d4b736981186eaa655b9b031f13405dff218d4142e3dd1524145a62",
        "daily.csv.orders.csv": "408def50af948fa00811a8c1a298c4c09d10a28249e4f2c5b2a38a3b7b77e0d1",
        "daily.csv.reservefirst.csv": "84dada1243b8db6038efa33af979c9cd3503e8e69d4a35b5873306e68e5c2d4c",
        "daily.csv.sales.csv": "12264cea40c77a8f167ae050acd12dd4d62821fab0b06bf1bb07f8fc5ac9bfc3",
        "daily.csv.slots.csv": "6dc8b4d5a2faf6ab006b11da28bb83d7feadb79bbfff526667ebc055bfe2750a",
    },
}


def verify_pilot_prefix_9files(full_root, pilot_root):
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
    require(len(matched) == 9, f"expected 9 prefix ledger files (incl. headfirst, reservefirst, lotrestore), got {len(matched)}")
    return matched


def load_lr_telemetry(lr_root):
    out = {}
    for r in read(lr_root / "daily.csv.lotrestore.csv"):
        out[key(r)] = {c: (v if c in ("date", "arm") else float(v)) for c, v in r.items()}
    return out


def verify_and_summarize_p2_identities(p2_arr, mask):
    sub = [r for r, ok in zip(p2_arr, mask) if ok]
    max_err_build_sum = 0.0
    max_err_restore_bud = 0.0
    max_err_rem_split = 0.0
    max_err_e2_r2_gap = 0.0
    max_err_head_cap = 0.0
    max_err_active_res = 0.0
    max_over_reserve = 0.0
    trig_days = restored_days = zero_restore_trig_days = non_trig_days = 0
    exhausted_days = sublot_days = 0
    fill_diffs_sum = 0
    flow_diff_sum = 0.0

    for r in sub:
        z = r["lr"]
        trig = int(z["r2_triggered"]) == 1
        if trig:
            trig_days += 1
            if int(z["restored_lots"]) > 0:
                restored_days += 1
            else:
                zero_restore_trig_days += 1
            if z["rem_reason_exhausted_nonhead_yuan"] > 1e-4:
                exhausted_days += 1
            if z["rem_reason_sublot_price_yuan"] > 1e-4:
                sublot_days += 1
        else:
            non_trig_days += 1
            require(int(z["restored_lots"]) == 0 and z["restored_build_reserved_yuan"] == 0.0, f"non-triggered day restored {r['date']}")

        max_err_build_sum = max(max_err_build_sum, abs(z["actual_p2_build_reserved_yuan"] - (z["ref_r2_build_reserved_yuan"] + z["restored_build_reserved_yuan"])))
        max_err_restore_bud = max(max_err_restore_bud, abs(z["restore_budget_yuan"] - (z["restored_build_reserved_yuan"] + z["remaining_restore_cash_yuan"])))
        max_err_rem_split = max(max_err_rem_split, abs(z["remaining_restore_cash_yuan"] - (z["rem_reason_exhausted_nonhead_yuan"] + z["rem_reason_sublot_price_yuan"])))
        max_err_e2_r2_gap = max(max_err_e2_r2_gap, abs((z["ref_e2_build_reserved_yuan"] - z["ref_r2_build_reserved_yuan"]) - (z["eligible_nonhead_gap_yuan"] + z["head_trimmed_build_excluded_yuan"])))
        max_err_head_cap = max(max_err_head_cap, abs(z["actual_p2_head_cap_yuan"] - z["ref_r2_head_cap_yuan"]))
        max_err_active_res = max(max_err_active_res, abs(z["actual_p2_active_reserved_yuan"] - z["ref_r2_active_reserved_yuan"]))
        max_over_reserve = max(max_over_reserve, (z["actual_p2_build_reserved_yuan"] + z["t0_reserve_yuan"]) - z["free_cash_yuan"])
        fill_diffs_sum += int(z["same_state_active_fill_diffs"])
        flow_diff_sum += z["same_state_active_flow_abs_diff"]

    require(max_err_build_sum < 1e-4, f"build_sum err {max_err_build_sum}")
    require(max_err_restore_bud < 1e-4, f"restore_bud err {max_err_restore_bud}")
    require(max_err_rem_split < 1e-4, f"rem_split err {max_err_rem_split}")
    require(max_err_e2_r2_gap < 1e-3, f"e2_r2_gap err {max_err_e2_r2_gap}")
    require(max_err_head_cap < 1e-6 and max_err_active_res < 1e-6, f"head_cap/active_res err {max_err_head_cap} {max_err_active_res}")
    require(max_over_reserve <= 1e-5, f"over_reserve {max_over_reserve}")
    require(fill_diffs_sum == 0 and flow_diff_sum == 0.0, f"same_state active fill diffs {fill_diffs_sum}")

    return {
        "sessions": len(sub),
        "r2_triggered_days": trig_days,
        "non_triggered_identical_days": non_trig_days,
        "restored_positive_days": restored_days,
        "triggered_but_zero_restore_days": zero_restore_trig_days,
        "rem_reason_exhausted_nonhead_days": exhausted_days,
        "rem_reason_sublot_price_days": sublot_days,
        "restored_lots_sum": int(sum(r["lr"]["restored_lots"] for r in sub)),
        "restored_slots_sum": int(sum(r["lr"]["restored_slots"] for r in sub)),
        "restored_from_zero_slots_sum": int(sum(r["lr"]["restored_from_zero_slots"] for r in sub)),
        "ref_e2_build_reserved_fee_incl_yuan_sum": sum(r["lr"]["ref_e2_build_reserved_yuan"] for r in sub),
        "ref_r2_build_reserved_fee_incl_yuan_sum": sum(r["lr"]["ref_r2_build_reserved_yuan"] for r in sub),
        "actual_p2_build_reserved_fee_incl_yuan_sum": sum(r["lr"]["actual_p2_build_reserved_yuan"] for r in sub),
        "t0_reserve_fee_incl_yuan_sum": sum(r["lr"]["t0_reserve_yuan"] for r in sub),
        "restore_budget_fee_incl_yuan_sum": sum(r["lr"]["restore_budget_yuan"] for r in sub),
        "eligible_nonhead_gap_fee_incl_yuan_sum": sum(r["lr"]["eligible_nonhead_gap_yuan"] for r in sub),
        "head_trimmed_build_excluded_fee_incl_yuan_sum": sum(r["lr"]["head_trimmed_build_excluded_yuan"] for r in sub),
        "restored_build_reserved_fee_incl_yuan_sum": sum(r["lr"]["restored_build_reserved_yuan"] for r in sub),
        "remaining_restore_cash_fee_incl_yuan_sum": sum(r["lr"]["remaining_restore_cash_yuan"] for r in sub),
        "rem_reason_exhausted_nonhead_fee_incl_yuan_sum": sum(r["lr"]["rem_reason_exhausted_nonhead_yuan"] for r in sub),
        "rem_reason_sublot_price_fee_incl_yuan_sum": sum(r["lr"]["rem_reason_sublot_price_yuan"] for r in sub),
        "remaining_eligible_nonhead_unrestored_fee_incl_yuan_sum": sum(r["lr"]["remaining_eligible_nonhead_yuan"] for r in sub),
        "same_state_active_fill_diffs_sum": fill_diffs_sum,
        "same_state_active_flow_abs_diff_sum": flow_diff_sum,
        "identity_max_abs_errors": {
            "actual_build_eq_r2_plus_restored": max_err_build_sum,
            "restore_budget_eq_restored_plus_rem": max_err_restore_bud,
            "rem_eq_exhausted_plus_sublot": max_err_rem_split,
            "e2_minus_r2_build_eq_nonhead_plus_head_excl": max_err_e2_r2_gap,
            "p2_head_cap_eq_r2_head_cap": max_err_head_cap,
            "p2_active_res_eq_r2_active_res": max_err_active_res,
            "max_over_t0_reserve_yuan": max_over_reserve,
        },
    }


def compute_continuous_head_drift(left_rows, right_rows, left_lot, right_lot):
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
        "left_head_pnl_0_yuan": left_lot["head"]["pnl_0_yuan"],
        "right_head_pnl_0_yuan": right_lot["head"]["pnl_0_yuan"],
        "head_pnl_0_diff_yuan": left_lot["head"]["pnl_0_yuan"] - right_lot["head"]["pnl_0_yuan"],
    }


def build_report(lr_root, work_ro, reservefirst_root, mode, out_json, out_csv=None, pilot_root=None):
    lr_audit = json.loads((lr_root / "d5a-metrics.json").read_bytes())["audit"]
    require(lr_audit["accounts"] == 2, "lotrestore run grid has 2 accounts")

    # 1. Verify ALL 8 v17 reservefirst SHAs & 8-file reproduction of R2!
    rf_shas = verify_sha_map(reservefirst_root, EXPECTED_RESERVEFIRST_SHAS[mode], "reservefirst_v17")
    files8 = (
        "daily.csv",
        "daily.csv.d5.csv",
        "daily.csv.cash.csv",
        "daily.csv.sales.csv",
        "daily.csv.slots.csv",
        "daily.csv.orders.csv",
        "daily.csv.headfirst.csv",
        "daily.csv.reservefirst.csv",
    )
    r2_vs_v17_parity = verify_arm_parity(
        lr_root, reservefirst_root, ("reservefirstR2_eq2_c2",), files8, "lotrestore_R2_vs_reservefirst_v17"
    )
    prefix_parity = verify_pilot_prefix_9files(lr_root, pilot_root) if (mode == "full" and pilot_root is not None) else None

    # 2. Load all 3 continuous accounts (E2 reused strictly read-only from v17; R2 & P2 from lr_root)
    acc_e2 = load_selected_arms(reservefirst_root, ("headfirstE_eq2_c2",), has_hf_csv=True)
    acc_lr = load_selected_arms(lr_root, ("reservefirstR2_eq2_c2", "lotrestoreP2_eq2_c2"), has_hf_csv=True)
    rf_tel_v17 = load_rf_telemetry(reservefirst_root)
    rf_tel_lr = load_rf_telemetry(lr_root)
    lr_tel = load_lr_telemetry(lr_root)
    for r in acc_e2["headfirstE_eq2_c2"]:
        r["rf"] = rf_tel_v17[r["date"], "headfirstE_eq2_c2", CAP]
    for arm in ("reservefirstR2_eq2_c2", "lotrestoreP2_eq2_c2"):
        for r in acc_lr[arm]:
            r["rf"] = rf_tel_lr[r["date"], arm, CAP]
            r["lr"] = lr_tel[r["date"], arm, CAP]

    accounts = {**acc_e2, **acc_lr}
    require(set(accounts.keys()) == set(ALL_3_ARMS), "all 3 accounts loaded")

    dates = [r["date"] for r in accounts["lotrestoreP2_eq2_c2"]]
    n = len(dates)
    require((mode == "pilot" and n == 24) or (mode == "full" and n == 308), f"mode/sessions {mode} {n}")
    for arm in ALL_3_ARMS:
        require([r["date"] for r in accounts[arm]] == dates, f"calendar mismatch on {arm}")

    # 3. Single-pass projection read + physical-share, fee, price & lot-breadth audit across all 3 accounts
    n_sz = len((work_ro / "codes.txt").read_text(encoding="utf-8").split())
    factors_list, _refs, lim_dn_list, lim_up_list, _rets = read_projection_factors_and_limits(work_ro, dates, n_sz)
    proj_by_date = {d: (factors_list[i], lim_up_list[i], lim_dn_list[i]) for i, d in enumerate(dates)}

    audit_e2, lots_e2 = audit_selected_arms_orders_lots_ticks(reservefirst_root, ("headfirstE_eq2_c2",), accounts, proj_by_date)
    audit_lr, lots_lr = audit_selected_arms_orders_lots_ticks(lr_root, ("reservefirstR2_eq2_c2", "lotrestoreP2_eq2_c2"), accounts, proj_by_date)
    lot_summaries = {**lots_e2, **lots_lr}
    total_price_anomalies = audit_e2["price_anomalies"] + audit_lr["price_anomalies"]
    total_unattributable = audit_e2["unattributable_events"] + audit_lr["unattributable_events"]
    require(total_price_anomalies == 0 and total_unattributable == 0, "price/unattributable audit failed")

    masks = slice_masks(dates)

    # 4. Same-overnight identity audit on P2 across all slices
    p2_identity_audit = {
        sname: verify_and_summarize_p2_identities(accounts["lotrestoreP2_eq2_c2"], m)
        for sname, m in masks.items()
    }

    # 5. Profiles for all 3 continuous accounts
    profiles = {}
    for arm in ALL_3_ARMS:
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
                "opening_nav_mean_yuan": fmean(r["prev_nav"] for r in sub),
                "opening_nav_first_yuan": sub[0]["prev_nav"],
                "opening_nav_last_yuan": sub[-1]["prev_nav"],
                "ending_nav_last_yuan": sub[-1]["nav"],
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
                "base_buy_ex_fee_yuan_sum": sum(r["base_buy"] for r in sub),
                "base_sell_ex_fee_yuan_sum": sum(r["base_sell"] for r in sub),
                "total_stock_turnover_ex_fee_yuan_sum": sum(
                    r["entry_buy"] + r["exit_sell"] + r["base_buy"] + r["base_sell"] for r in sub
                ),
                "head_orders_sum": int(sum(r["head_orders"] for r in sub)),
                "head_fills_sum": int(sum(r["head_fills"] for r in sub)),
                "t0_fee_yuan_sum": sum(r["cost_yuan"] for r in sub),
                "base_fee_yuan_sum": sum(r["base_fee"] for r in sub),
                "future_fee_yuan_sum": sum(r["future_fee"] for r in sub),
                "impact_yuan_sum": sum(r["impact"] for r in sub),
                "t0_tick1_fee_bp_mean": fmean(r["t0_tick1_fee_bp"] for r in sub),
                "t0_bp1_fee_bp_mean": fmean(r["t0_bp1_fee_bp"] for r in sub),
                "all_equity_tick1_fee_bp_mean": fmean(r["all_tick1_fee_bp"] for r in sub),
                "all_equity_bp1_fee_bp_mean": fmean(r["all_bp1_fee_bp"] for r in sub),
                "budget_and_head_constraint_fee_incl": summarize_head_constraint(arr, m),
            }
        profiles[arm] = {
            "by_slice": by_slice,
            "full_lot_breadth": strip_private(lot_summaries[arm]),
        }

    # 6. Continuous drift audit (P2 vs R2, P2 vs E2)
    continuous_drift = {
        "P2_vs_R2_head_drift": compute_continuous_head_drift(
            accounts["lotrestoreP2_eq2_c2"], accounts["reservefirstR2_eq2_c2"],
            lot_summaries["lotrestoreP2_eq2_c2"], lot_summaries["reservefirstR2_eq2_c2"],
        ),
        "P2_vs_E2_head_drift": compute_continuous_head_drift(
            accounts["lotrestoreP2_eq2_c2"], accounts["headfirstE_eq2_c2"],
            lot_summaries["lotrestoreP2_eq2_c2"], lot_summaries["headfirstE_eq2_c2"],
        ),
    }

    # 7. Dual-stress contrasts
    contrast_defs = {
        "primary_P2_minus_R2": ("lotrestoreP2_eq2_c2", "reservefirstR2_eq2_c2"),
        "aux_P2_minus_E2": ("lotrestoreP2_eq2_c2", "headfirstE_eq2_c2"),
        "ref_R2_minus_E2": ("reservefirstR2_eq2_c2", "headfirstE_eq2_c2"),
    }
    contrasts = {
        cname: compute_dual_stress_contrast(accounts, lhs, rhs, dates, masks)
        for cname, (lhs, rhs) in contrast_defs.items()
    }

    # 8. Strictly anonymous daily CSV (reconstructs every single P2 same-state identity + dual-stress contrasts)
    csv_sha = None
    if out_csv is not None:
        out_csv_path = Path(out_csv)
        fieldnames = [
            "date", "month", "day_idx",
            "in_first_154", "in_second_154", "in_dev_ex20_ex924", "in_eval_248", "in_old_last60",
            "index2000_bp",
            "P2_r2_triggered", "P2_free_cash_fee_incl", "P2_target_fee_incl",
            "P2_ref_e2_build_reserved_fee_incl", "P2_ref_r2_build_reserved_fee_incl", "P2_actual_build_reserved_fee_incl",
            "P2_ref_r2_head_cap_fee_incl", "P2_actual_head_cap_fee_incl",
            "P2_ref_r2_active_reserved_fee_incl", "P2_actual_active_reserved_fee_incl",
            "P2_t0_reserve_fee_incl", "P2_restore_budget_fee_incl",
            "P2_eligible_nonhead_gap_fee_incl", "P2_head_trimmed_build_excluded_fee_incl",
            "P2_restored_build_reserved_fee_incl", "P2_remaining_restore_cash_fee_incl",
            "P2_remaining_eligible_nonhead_fee_incl", "P2_rem_reason_exhausted_nonhead_fee_incl", "P2_rem_reason_sublot_price_fee_incl",
            "P2_restored_lots", "P2_restored_slots", "P2_restored_from_zero_slots", "P2_restore_rounds",
            "P2_same_state_active_fill_diffs",
        ]
        for arm in ALL_3_ARMS:
            s = ARM_SHORT[arm]
            fieldnames.extend([
                f"{s}_prev_nav", f"{s}_nav", f"{s}_ex_bp", f"{s}_net_bp",
                f"{s}_t0_direct_bp", f"{s}_t0_carry_bp", f"{s}_base_alpha_bp", f"{s}_cash_drag_bp",
                f"{s}_im_beta_bp", f"{s}_im_basis_bp", f"{s}_future_contracts", f"{s}_opening_cash_ratio",
                f"{s}_buffer_fee_incl", f"{s}_head_cap_fee_incl", f"{s}_budget_fee_incl",
                f"{s}_head_reserved_fee_incl", f"{s}_remaining_slack_fee_incl",
                f"{s}_entry_buy_ex_fee", f"{s}_exit_sell_ex_fee", f"{s}_buy_spent_fee_incl",
                f"{s}_base_buy_ex_fee", f"{s}_base_sell_ex_fee",
                f"{s}_t0_fee_yuan", f"{s}_base_fee_yuan", f"{s}_future_fee_yuan", f"{s}_impact_yuan",
                f"{s}_head_fills", f"{s}_remaining_names",
                f"{s}_t0_tick1_fee_bp", f"{s}_t0_bp1_fee_bp",
                f"{s}_all_tick1_fee_bp", f"{s}_all_bp1_fee_bp",
            ])
        csv_pairs = (
            ("P2_R2", "lotrestoreP2_eq2_c2", "reservefirstR2_eq2_c2"),
            ("P2_E2", "lotrestoreP2_eq2_c2", "headfirstE_eq2_c2"),
            ("R2_E2", "reservefirstR2_eq2_c2", "headfirstE_eq2_c2"),
        )
        for tag, _, _ in csv_pairs:
            fieldnames.extend([
                f"{tag}_ex0_bp", f"{tag}_net0_bp",
                f"{tag}_t0_ex0_5t_bp", f"{tag}_t0_ex1_0t_bp", f"{tag}_t0_ex1_0bp_bp",
                f"{tag}_all_ex0_5t_bp", f"{tag}_all_ex1_0t_bp", f"{tag}_all_ex1_0bp_bp",
            ])

        with out_csv_path.open("wt", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for i, d in enumerate(dates):
                z = accounts["lotrestoreP2_eq2_c2"][i]["lr"]
                row_out = {
                    "date": d, "month": d[:7], "day_idx": i,
                    "in_first_154": int(masks["first_154"][i]) if mode == "full" else 0,
                    "in_second_154": int(masks["second_154"][i]) if mode == "full" else 0,
                    "in_dev_ex20_ex924": int(masks["dev_ex20_ex924"][i]) if mode == "full" else 0,
                    "in_eval_248": int(masks["eval_248"][i]) if mode == "full" else 0,
                    "in_old_last60": int(masks["old_last60"][i]) if mode == "full" else 0,
                    "index2000_bp": accounts["lotrestoreP2_eq2_c2"][i]["index2000"] * 1e4,
                    "P2_r2_triggered": int(z["r2_triggered"]),
                    "P2_free_cash_fee_incl": z["free_cash_yuan"],
                    "P2_target_fee_incl": z["target_yuan"],
                    "P2_ref_e2_build_reserved_fee_incl": z["ref_e2_build_reserved_yuan"],
                    "P2_ref_r2_build_reserved_fee_incl": z["ref_r2_build_reserved_yuan"],
                    "P2_actual_build_reserved_fee_incl": z["actual_p2_build_reserved_yuan"],
                    "P2_ref_r2_head_cap_fee_incl": z["ref_r2_head_cap_yuan"],
                    "P2_actual_head_cap_fee_incl": z["actual_p2_head_cap_yuan"],
                    "P2_ref_r2_active_reserved_fee_incl": z["ref_r2_active_reserved_yuan"],
                    "P2_actual_active_reserved_fee_incl": z["actual_p2_active_reserved_yuan"],
                    "P2_t0_reserve_fee_incl": z["t0_reserve_yuan"],
                    "P2_restore_budget_fee_incl": z["restore_budget_yuan"],
                    "P2_eligible_nonhead_gap_fee_incl": z["eligible_nonhead_gap_yuan"],
                    "P2_head_trimmed_build_excluded_fee_incl": z["head_trimmed_build_excluded_yuan"],
                    "P2_restored_build_reserved_fee_incl": z["restored_build_reserved_yuan"],
                    "P2_remaining_restore_cash_fee_incl": z["remaining_restore_cash_yuan"],
                    "P2_remaining_eligible_nonhead_fee_incl": z["remaining_eligible_nonhead_yuan"],
                    "P2_rem_reason_exhausted_nonhead_fee_incl": z["rem_reason_exhausted_nonhead_yuan"],
                    "P2_rem_reason_sublot_price_fee_incl": z["rem_reason_sublot_price_yuan"],
                    "P2_restored_lots": int(z["restored_lots"]),
                    "P2_restored_slots": int(z["restored_slots"]),
                    "P2_restored_from_zero_slots": int(z["restored_from_zero_slots"]),
                    "P2_restore_rounds": int(z["restore_rounds"]),
                    "P2_same_state_active_fill_diffs": int(z["same_state_active_fill_diffs"]),
                }
                for arm in ALL_3_ARMS:
                    s = ARM_SHORT[arm]
                    r = accounts[arm][i]
                    hf = r["hf"]
                    row_out.update({
                        f"{s}_prev_nav": r["prev_nav"], f"{s}_nav": r["nav"],
                        f"{s}_ex_bp": r["ex_bp"], f"{s}_net_bp": r["net_bp"],
                        f"{s}_t0_direct_bp": r["direct_bp"], f"{s}_t0_carry_bp": r["carry_bp"],
                        f"{s}_base_alpha_bp": r["base_alpha_bp"], f"{s}_cash_drag_bp": r["cash_drag_bp"],
                        f"{s}_im_beta_bp": r["im_beta_bp"], f"{s}_im_basis_bp": r["im_basis_bp"],
                        f"{s}_future_contracts": r["future_contracts"], f"{s}_opening_cash_ratio": r["opening_cash_ratio"],
                        f"{s}_buffer_fee_incl": hf["buffer_yuan"], f"{s}_head_cap_fee_incl": hf["head_cap_yuan"],
                        f"{s}_budget_fee_incl": hf["budget"],
                        f"{s}_head_reserved_fee_incl": hf["final_head_reserved"],
                        f"{s}_remaining_slack_fee_incl": hf["remaining_slack"],
                        f"{s}_entry_buy_ex_fee": r["entry_buy"], f"{s}_exit_sell_ex_fee": r["exit_sell"],
                        f"{s}_buy_spent_fee_incl": r["buy_spent"],
                        f"{s}_base_buy_ex_fee": r["base_buy"], f"{s}_base_sell_ex_fee": r["base_sell"],
                        f"{s}_t0_fee_yuan": r["cost_yuan"], f"{s}_base_fee_yuan": r["base_fee"],
                        f"{s}_future_fee_yuan": r["future_fee"], f"{s}_impact_yuan": r["impact"],
                        f"{s}_head_fills": r["head_fills"], f"{s}_remaining_names": r["remaining_names"],
                        f"{s}_t0_tick1_fee_bp": r["t0_tick1_fee_bp"], f"{s}_t0_bp1_fee_bp": r["t0_bp1_fee_bp"],
                        f"{s}_all_tick1_fee_bp": r["all_tick1_fee_bp"], f"{s}_all_bp1_fee_bp": r["all_bp1_fee_bp"],
                    })
                for tag, lhs, rhs in csv_pairs:
                    la, ra = accounts[lhs][i], accounts[rhs][i]
                    exd = la["ex_bp"] - ra["ex_bp"]
                    t0_t1d = la["t0_tick1_fee_bp"] - ra["t0_tick1_fee_bp"]
                    t0_b1d = la["t0_bp1_fee_bp"] - ra["t0_bp1_fee_bp"]
                    all_t1d = la["all_tick1_fee_bp"] - ra["all_tick1_fee_bp"]
                    all_b1d = la["all_bp1_fee_bp"] - ra["all_bp1_fee_bp"]
                    row_out.update({
                        f"{tag}_ex0_bp": exd,
                        f"{tag}_net0_bp": la["net_bp"] - ra["net_bp"],
                        f"{tag}_t0_ex0_5t_bp": exd - 0.5 * t0_t1d,
                        f"{tag}_t0_ex1_0t_bp": exd - t0_t1d,
                        f"{tag}_t0_ex1_0bp_bp": exd - t0_b1d,
                        f"{tag}_all_ex0_5t_bp": exd - 0.5 * all_t1d,
                        f"{tag}_all_ex1_0t_bp": exd - all_t1d,
                        f"{tag}_all_ex1_0bp_bp": exd - all_b1d,
                    })
                w.writerow(row_out)
        csv_sha = sha(out_csv_path)

    report = {
        "schema": "lotrestore-v18-report",
        "mode": mode,
        "sessions": n,
        "capital_yuan": CAP,
        "target_cash_pct": 2,
        "fee_labeling_convention": {
            "fee_incl_fields": "free_cash, target, build_reserved, restored_build_reserved, restore_budget, remaining_restore_cash, head_cap, t0_reserve, buffer, budget, reserved, buy_spent, head_paid include buy_fee=0.00009 (含买费 0.9bp)",
            "ex_fee_fields": "entry_buy, exit_sell, base_buy, base_sell, total_stock_turnover are pure trade notional excluding exchange fees (不含费成交额)",
        },
        "dual_stress_convention": {
            "t0_two_leg": "Extra 0.5/1.0 tick or 1bp applied ONLY to T0 entry/exit stock fills",
            "all_equity_incl_base": "Extra 0.5/1.0 tick or 1bp applied to ALL stock fills (T0 + Base Build/Reduce/Repair), zero double-counting",
            "stress_sensitivity_only": True,
            "no_claim_original_price_omitted_impact": True,
            "no_double_counting_existing_impact_or_fees": True,
        },
        "verification": {
            "d5_independent_audit_lotrestore_2arms": lr_audit,
            "reused_v17_reservefirst_8files_shas_verified": rf_shas,
            "lotrestore_R2_vs_reservefirst_v17_reproduction_8files": r2_vs_v17_parity,
            "pilot_prefix_parity_9files": prefix_parity,
            "orders_physical_share_and_price_audit": {
                "v17_E2": audit_e2,
                "lotrestore_R2_P2": audit_lr,
                "total_price_anomalies": total_price_anomalies,
                "total_unattributable_events": total_unattributable,
            },
        },
        "p2_same_state_identity_audit": p2_identity_audit,
        "continuous_head_drift": continuous_drift,
        "profiles": profiles,
        "contrasts": contrasts,
        "lotrestore_daily_csv": Path(out_csv).name if out_csv else None,
        "lotrestore_daily_csv_sha256": csv_sha,
    }
    Path(out_json).write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    if mode == "full":
        p2r2 = contrasts["primary_P2_minus_R2"]["dev_308"]
        p2e2 = contrasts["aux_P2_minus_E2"]["dev_308"]
        pid = p2_identity_audit["dev_308"]
        print(json.dumps({
            "mode": mode,
            "sessions": n,
            "total_price_anomalies": total_price_anomalies,
            "total_unattributable_events": total_unattributable,
            "p2_triggered_days": pid["r2_triggered_days"],
            "p2_restored_days": pid["restored_positive_days"],
            "p2_restored_build_e8": round(pid["restored_build_reserved_fee_incl_yuan_sum"] / 1e8, 4),
            "p2_remaining_restore_cash_e8": round(pid["remaining_restore_cash_fee_incl_yuan_sum"] / 1e8, 4),
            "dev308_P2_R2_ex0_bp": round(p2r2["ex_0tick"]["mean_bp"], 4),
            "dev308_P2_R2_t0_1t_bp": round(p2r2["t0_two_leg_stress"]["ex_1_0tick"]["mean_bp"], 4),
            "dev308_P2_R2_all_1t_bp": round(p2r2["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
            "dev308_P2_E2_ex0_bp": round(p2e2["ex_0tick"]["mean_bp"], 4),
            "dev308_P2_E2_t0_1t_bp": round(p2e2["t0_two_leg_stress"]["ex_1_0tick"]["mean_bp"], 4),
            "dev308_P2_E2_all_1t_bp": round(p2e2["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
            "csv_sha256": csv_sha,
        }, indent=2))
    else:
        print(json.dumps({
            "mode": mode,
            "sessions": n,
            "pilot_verified": True,
            "total_price_anomalies": total_price_anomalies,
        }))


if __name__ == "__main__":
    lr_root = Path(sys.argv[1])
    work_ro = Path(sys.argv[2])
    reservefirst_root = Path(sys.argv[3])
    mode = sys.argv[4]
    out_json = Path(sys.argv[5])
    out_csv = Path(sys.argv[6]) if len(sys.argv) > 6 and sys.argv[6] != "-" else None
    pilot_root = Path(sys.argv[7]) if len(sys.argv) > 7 else None
    build_report(lr_root, work_ro, reservefirst_root, mode, out_json, out_csv, pilot_root)
