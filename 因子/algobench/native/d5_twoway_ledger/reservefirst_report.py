"""[reservefirst] v17 先备T0头部后建仓（R2）完整审计、旧账SHA与E2七文件复现、Build挤占与共用容量交互拆解、双口径压力（T0两腿 & 含底仓全股票）及匿名逐日表。"""
import csv
from itertools import zip_longest
import json
from pathlib import Path
from statistics import fmean
import sys

from cashfive_report import strip_private
from exitcapacity_report import (
    hac5_stats,
    max_drawdown_from_returns,
    series_stats,
    slice_masks,
)
from flowaccount_report import verify_baseline_shas
from headcash_report import (
    EXPECTED_CASHBRIDGE_SHAS,
    EXPECTED_HEADFIRST_SHAS,
    audit_selected_arms_orders_lots_ticks,
    load_selected_arms,
    summarize_head_constraint,
    verify_arm_parity,
    verify_sha_map,
)
from reservefirst_grid import CAP
from tickstress_report import read_projection_factors_and_limits
from verify import key, read, require, sha

ALL_5_ARMS = (
    "base_only_c2",
    "equal_2_c2",
    "headfirstE_eq2_c2",
    "reservefirstR2_eq2_c2",
    "headfirstE_eq2_c3",
)

ARM_SHORT = {
    "base_only_c2": "B2",
    "equal_2_c2": "Q2",
    "headfirstE_eq2_c2": "E2",
    "reservefirstR2_eq2_c2": "R2",
    "headfirstE_eq2_c3": "E3",
}

EXPECTED_HEADCASH_SHAS = {
    "pilot": {
        "daily.csv": "3ec482a59ad2ae090efc5d2fca855bce17c5cbe30d5d148f92b6e6198327dca7",
        "daily.csv.cash.csv": "db119eccc3059e0944dd4da4fd46dbaac93d8f9303512f24f5b3255363f2b817",
        "daily.csv.d5.csv": "ddd5eb84f10c2e4cde7bb6958e78b4e8db225b80f907f07548ed58f61c97960a",
        "daily.csv.headfirst.csv": "97aa27648ca920a4845617fb4d94c2633cefea302fee581c3307a673271e893c",
        "daily.csv.orders.csv": "f4db0b01f3612d5bac645e12677757ddf904a65c51cf95f4559202f487dec672",
        "daily.csv.sales.csv": "6dcb7c06dcf543f548602427041b3c616b710d0c70bee286896a43e6d1b174e7",
        "daily.csv.slots.csv": "7f75f92643326b8ae4ac42bb618150eaa81be7dc5b2f43563fa29d1b6d87a082",
    },
    "full": {
        "daily.csv": "27028add7c99a71c6964506dd51748a7f6f8f5195b42244c833c3dbb64bc3b15",
        "daily.csv.cash.csv": "b8e10b5568e88694bb75e3e3a8182e55bdc580ef0488d8b6403600971e97f935",
        "daily.csv.d5.csv": "6c363bfcaf8abff9a6f3091d96d06a2baf6f1631fe5df4f8d5aca4d8f5d7f9d2",
        "daily.csv.headfirst.csv": "9d8a7e0996a9e5c17479eafb3d74b51601030337fb01c1de516e58eb9da54216",
        "daily.csv.orders.csv": "0592ef111eddf2522dc5469c494bc8ec713276b6ddf0658338cb71b8b92a377b",
        "daily.csv.sales.csv": "9b09c09199fe78e10677b413283a76b58a6287a97d908d854e706fff71c7c288",
        "daily.csv.slots.csv": "9a48d5ff0d1b0ab6108a6378ee464a7cc5af59a8b6b6d44158a2e8690082f4ca",
    },
}


def verify_pilot_prefix_8files(full_root, pilot_root):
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
    require(len(matched) == 8, f"expected 8 prefix ledger files (incl. headfirst.csv & reservefirst.csv), got {len(matched)}")
    return matched


def load_rf_telemetry(rf_root):
    out = {}
    for r in read(rf_root / "daily.csv.reservefirst.csv"):
        out[key(r)] = {c: (v if c in ("date", "arm") else float(v)) for c, v in r.items()}
    return out


def compute_dual_stress_contrast(accounts, left_arm, right_arm, dates, masks):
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
    out = {}
    for sname, m in masks.items():
        idxs = [i for i, ok in enumerate(m) if ok]
        sdates = [dates[i] for i in idxs]
        ex0, net0 = [], []
        t0_t1, t0_b1 = [], []
        all_t1, all_b1 = [], []
        cd = {k: [] for k, _ in comp_cols}
        for i in idxs:
            la, ra = accounts[left_arm][i], accounts[right_arm][i]
            ex0.append(la["ex_bp"] - ra["ex_bp"])
            net0.append(la["net_bp"] - ra["net_bp"])
            t0_t1.append(la["t0_tick1_fee_bp"] - ra["t0_tick1_fee_bp"])
            t0_b1.append(la["t0_bp1_fee_bp"] - ra["t0_bp1_fee_bp"])
            all_t1.append(la["all_tick1_fee_bp"] - ra["all_tick1_fee_bp"])
            all_b1.append(la["all_bp1_fee_bp"] - ra["all_bp1_fee_bp"])
            for ck, col in comp_cols:
                cd[ck].append(la[col] - ra[col])

        t0_05 = [x - 0.5 * c for x, c in zip(ex0, t0_t1)]
        t0_10 = [x - 1.0 * c for x, c in zip(ex0, t0_t1)]
        t0_1b = [x - 1.0 * c for x, c in zip(ex0, t0_b1)]
        all_05 = [x - 0.5 * c for x, c in zip(ex0, all_t1)]
        all_10 = [x - 1.0 * c for x, c in zip(ex0, all_t1)]
        all_1b = [x - 1.0 * c for x, c in zip(ex0, all_b1)]

        m_ex0 = fmean(ex0)
        m_t0_t1 = fmean(t0_t1)
        m_t0_b1 = fmean(t0_b1)
        m_all_t1 = fmean(all_t1)
        m_all_b1 = fmean(all_b1)

        out[sname] = {
            "ex_0tick": series_stats(ex0, sdates),
            "net_0tick": series_stats(net0, sdates),
            "t0_two_leg_stress": {
                "ex_0_5tick": series_stats(t0_05, sdates),
                "ex_1_0tick": series_stats(t0_10, sdates),
                "ex_1_0bp": series_stats(t0_1b, sdates),
                "added_cost_tick1_bp_mean": m_t0_t1,
                "added_cost_bp1_bp_mean": m_t0_b1,
                "breakeven_ticks_per_leg": (m_ex0 / m_t0_t1) if abs(m_t0_t1) > 1e-12 else None,
                "breakeven_bp_per_leg": (m_ex0 / m_t0_b1) if abs(m_t0_b1) > 1e-12 else None,
            },
            "all_equity_incl_base_stress": {
                "ex_0_5tick": series_stats(all_05, sdates),
                "ex_1_0tick": series_stats(all_10, sdates),
                "ex_1_0bp": series_stats(all_1b, sdates),
                "added_cost_tick1_bp_mean": m_all_t1,
                "added_cost_bp1_bp_mean": m_all_b1,
                "breakeven_ticks_per_leg": (m_ex0 / m_all_t1) if abs(m_all_t1) > 1e-12 else None,
                "breakeven_bp_per_leg": (m_ex0 / m_all_b1) if abs(m_all_b1) > 1e-12 else None,
            },
            "components_bp_mean": {k: fmean(v) for k, v in cd.items()},
            "turnover_and_fees_diff_yuan_sum": {
                "planned_head_reserved_diff_fee_incl": sum(accounts[left_arm][i]["hf"]["final_head_reserved"] - accounts[right_arm][i]["hf"]["final_head_reserved"] for i in idxs),
                "entry_buy_diff_ex_fee": sum(accounts[left_arm][i]["entry_buy"] - accounts[right_arm][i]["entry_buy"] for i in idxs),
                "exit_sell_diff_ex_fee": sum(accounts[left_arm][i]["exit_sell"] - accounts[right_arm][i]["exit_sell"] for i in idxs),
                "buy_spent_diff_fee_incl": sum(accounts[left_arm][i]["buy_spent"] - accounts[right_arm][i]["buy_spent"] for i in idxs),
                "base_buy_diff_ex_fee": sum(accounts[left_arm][i]["base_buy"] - accounts[right_arm][i]["base_buy"] for i in idxs),
                "base_sell_diff_ex_fee": sum(accounts[left_arm][i]["base_sell"] - accounts[right_arm][i]["base_sell"] for i in idxs),
                "total_stock_turnover_diff_ex_fee": sum(
                    (accounts[left_arm][i]["entry_buy"] + accounts[left_arm][i]["exit_sell"] + accounts[left_arm][i]["base_buy"] + accounts[left_arm][i]["base_sell"])
                    - (accounts[right_arm][i]["entry_buy"] + accounts[right_arm][i]["exit_sell"] + accounts[right_arm][i]["base_buy"] + accounts[right_arm][i]["base_sell"])
                    for i in idxs
                ),
                "t0_fee_diff": sum(accounts[left_arm][i]["cost_yuan"] - accounts[right_arm][i]["cost_yuan"] for i in idxs),
                "base_fee_diff": sum(accounts[left_arm][i]["base_fee"] - accounts[right_arm][i]["base_fee"] for i in idxs),
                "future_fee_diff": sum(accounts[left_arm][i]["future_fee"] - accounts[right_arm][i]["future_fee"] for i in idxs),
                "impact_diff": sum(accounts[left_arm][i]["impact"] - accounts[right_arm][i]["impact"] for i in idxs),
            },
        }
    return out


def summarize_rf_crowding(arr, mask):
    sub = [r for r, ok in zip(arr, mask) if ok]
    trig_days = sum(1 for r in sub if int(r["rf"]["triggered"]) == 1)
    nogap_days = len(sub) - trig_days
    fc_lt_days = sum(1 for r in sub if r["rf"]["free_cash_below_need_yuan"] > 1e-4)
    beyond_days = sum(1 for r in sub if r["rf"]["beyond_target_need_yuan"] > 1e-4)
    shared_days = sum(1 for r in sub if int(r["rf"]["shared_build_head_slots"]) > 0)
    return {
        "sessions": len(sub),
        "triggered_gap_days": trig_days,
        "no_gap_days": nogap_days,
        "free_cash_below_need_days": fc_lt_days,
        "beyond_target_need_days": beyond_days,
        "shared_build_head_interaction_days": shared_days,
        "shared_build_head_slots_sum": int(sum(r["rf"]["shared_build_head_slots"] for r in sub)),
        "shared_build_head_raw_gain_shares_sum": sum(r["rf"]["shared_build_head_raw_gain"] for r in sub),
        "free_cash_fee_incl_yuan_sum": sum(r["rf"]["free_cash_yuan"] for r in sub),
        "target_fee_incl_yuan_sum": sum(r["rf"]["target_yuan"] for r in sub),
        "build_requested_fee_incl_yuan_sum": sum(r["rf"]["build_requested_yuan"] for r in sub),
        "ref_build_reserved_fee_incl_yuan_sum": sum(r["rf"]["ref_build_reserved_yuan"] for r in sub),
        "actual_build_reserved_fee_incl_yuan_sum": sum(r["rf"]["actual_build_reserved_yuan"] for r in sub),
        "build_cut_reserved_fee_incl_yuan_sum": sum(r["rf"]["build_cut_reserved_yuan"] for r in sub),
        "build_unfilled_vs_requested_fee_incl_yuan_sum": sum(
            max(0.0, r["rf"]["build_requested_yuan"] - r["rf"]["actual_build_reserved_yuan"]) for r in sub
        ),
        "ref_head_cap_fee_incl_yuan_sum": sum(r["rf"]["ref_head_cap_yuan"] for r in sub),
        "actual_head_cap_fee_incl_yuan_sum": sum(r["rf"]["actual_head_cap_yuan"] for r in sub),
        "head_cap_shared_gain_fee_incl_yuan_sum": sum(r["rf"]["head_cap_shared_gain_yuan"] for r in sub),
        "ref_buffer_fee_incl_yuan_sum": sum(r["rf"]["ref_buffer_yuan"] for r in sub),
        "actual_buffer_fee_incl_yuan_sum": sum(r["rf"]["actual_buffer_yuan"] for r in sub),
        "need_in_target_fee_incl_yuan_sum": sum(r["rf"]["need_in_target_yuan"] for r in sub),
        "crowded_in_target_gap_fee_incl_yuan_sum": sum(r["rf"]["crowded_in_target_gap_yuan"] for r in sub),
        "crowded_by_build_fee_incl_yuan_sum": sum(r["rf"]["crowded_by_build_yuan"] for r in sub),
        "free_cash_below_need_fee_incl_yuan_sum": sum(r["rf"]["free_cash_below_need_yuan"] for r in sub),
        "beyond_target_need_fee_incl_yuan_sum": sum(r["rf"]["beyond_target_need_yuan"] for r in sub),
        "actual_base_buy_ex_fee_yuan_sum": sum(r["base_buy"] for r in sub),
        "actual_base_sell_ex_fee_yuan_sum": sum(r["base_sell"] for r in sub),
    }


def build_report(rf_root, work_ro, prefund_root, cashbridge_root, headfirst_root, headcash_root, mode, out_json, out_csv=None, pilot_root=None):
    rf_audit = json.loads((rf_root / "d5a-metrics.json").read_bytes())["audit"]
    require(rf_audit["accounts"] == 2, "reservefirst run grid has 2 accounts")

    # 1. Verify ALL reused old ledger SHAs & E2 7-file reproduction vs v16 headcash!
    prefund_shas = verify_baseline_shas(prefund_root, mode)
    cashbridge_shas = verify_sha_map(cashbridge_root, EXPECTED_CASHBRIDGE_SHAS[mode], "cashbridge")
    headfirst_shas = verify_sha_map(headfirst_root, EXPECTED_HEADFIRST_SHAS[mode], "headfirst_v15")
    headcash_shas = verify_sha_map(headcash_root, EXPECTED_HEADCASH_SHAS[mode], "headcash_v16")

    files7 = (
        "daily.csv",
        "daily.csv.d5.csv",
        "daily.csv.cash.csv",
        "daily.csv.sales.csv",
        "daily.csv.slots.csv",
        "daily.csv.orders.csv",
        "daily.csv.headfirst.csv",
    )
    e2_vs_v16_parity = verify_arm_parity(
        rf_root, headcash_root, ("headfirstE_eq2_c2",), files7, "reservefirst_E2_vs_headcash_v16"
    )
    prefix_parity = verify_pilot_prefix_8files(rf_root, pilot_root) if (mode == "full" and pilot_root is not None) else None

    # 2. Load all 5 continuous accounts (B2, Q2, E3 reused strictly read-only; E2 & R2 from rf_root)
    acc_cb = load_selected_arms(cashbridge_root, ("base_only_c2",), has_hf_csv=False)
    acc_pf = load_selected_arms(prefund_root, ("equal_2_c2",), has_hf_csv=False)
    acc_hf = load_selected_arms(headfirst_root, ("headfirstE_eq2_c3",), has_hf_csv=True)
    acc_rf = load_selected_arms(rf_root, ("headfirstE_eq2_c2", "reservefirstR2_eq2_c2"), has_hf_csv=True)
    rf_tel = load_rf_telemetry(rf_root)
    for arm in ("headfirstE_eq2_c2", "reservefirstR2_eq2_c2"):
        for r in acc_rf[arm]:
            r["rf"] = rf_tel[r["date"], arm, CAP]

    accounts = {**acc_cb, **acc_pf, **acc_hf, **acc_rf}
    require(set(accounts.keys()) == set(ALL_5_ARMS), "all 5 accounts loaded")

    dates = [r["date"] for r in accounts["headfirstE_eq2_c2"]]
    n = len(dates)
    require((mode == "pilot" and n == 24) or (mode == "full" and n == 308), f"mode/sessions {mode} {n}")
    for arm in ALL_5_ARMS:
        require([r["date"] for r in accounts[arm]] == dates, f"calendar mismatch on {arm}")
        for i in range(n):
            require(
                abs(accounts[arm][i]["index2000"] - accounts["headfirstE_eq2_c2"][i]["index2000"]) < 1e-12,
                f"index2000 mismatch on {arm} day {i}",
            )

    # 3. Single-pass projection read + physical-share, fee, price & lot-breadth audit across all 5 accounts
    n_sz = len((work_ro / "codes.txt").read_text(encoding="utf-8").split())
    factors_list, _refs, lim_dn_list, lim_up_list, _rets = read_projection_factors_and_limits(work_ro, dates, n_sz)
    proj_by_date = {d: (factors_list[i], lim_up_list[i], lim_dn_list[i]) for i, d in enumerate(dates)}

    audit_cb, lots_cb = audit_selected_arms_orders_lots_ticks(cashbridge_root, ("base_only_c2",), accounts, proj_by_date)
    audit_pf, lots_pf = audit_selected_arms_orders_lots_ticks(prefund_root, ("equal_2_c2",), accounts, proj_by_date)
    audit_hf, lots_hf = audit_selected_arms_orders_lots_ticks(headfirst_root, ("headfirstE_eq2_c3",), accounts, proj_by_date)
    audit_rf, lots_rf = audit_selected_arms_orders_lots_ticks(rf_root, ("headfirstE_eq2_c2", "reservefirstR2_eq2_c2"), accounts, proj_by_date)
    lot_summaries = {**lots_cb, **lots_pf, **lots_hf, **lots_rf}
    total_price_anomalies = audit_cb["price_anomalies"] + audit_pf["price_anomalies"] + audit_hf["price_anomalies"] + audit_rf["price_anomalies"]
    total_unattributable = audit_cb["unattributable_events"] + audit_pf["unattributable_events"] + audit_hf["unattributable_events"] + audit_rf["unattributable_events"]
    require(total_price_anomalies == 0 and total_unattributable == 0, "price/unattributable audit failed")

    masks = slice_masks(dates)

    # 4. Profiles for all 5 continuous accounts
    profiles = {}
    for arm in ALL_5_ARMS:
        arr = accounts[arm]
        by_slice = {}
        for sname, m in masks.items():
            sub = [r for r, ok in zip(arr, m) if ok]
            sdates = [r["date"] for r in sub]
            mdd_nav, cum_nav = max_drawdown_from_returns([r["ret"] for r in sub])
            mdd_ex, cum_ex = max_drawdown_from_returns([r["ex"] for r in sub])
            mdd_net, cum_net = max_drawdown_from_returns([r["net"] for r in sub])
            card = {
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
            if arm in ("headfirstE_eq2_c2", "reservefirstR2_eq2_c2"):
                card["reservefirst_crowding_fee_incl"] = summarize_rf_crowding(arr, m)
            by_slice[sname] = card
        profiles[arm] = {
            "by_slice": by_slice,
            "full_lot_breadth": strip_private(lot_summaries[arm]),
        }

    # 5. Deferred-build vs subsequent catch-up diagnostic (explicitly separating gap days vs non-gap days)
    r2_arr = accounts["reservefirstR2_eq2_c2"]
    e2_arr = accounts["headfirstE_eq2_c2"]
    gap_mask_r2 = [int(r["rf"]["triggered"]) == 1 for r in r2_arr]
    deferred_catchup_audit = {
        "identifiability_note": (
            "Daily base target shares update dynamically with NAV, price drift, and index membership, so individual "
            "deferred Build shares cannot be tagged 1-to-1 as deferred catch-up vs fresh rebalance on future days "
            "without an arbitrary FIFO assumption. We therefore report exact same-day Build reservation cut on R2 "
            "(ref_build_reserved - actual_build_reserved, fee-incl) and exact R2-vs-E2 realized base_buy/base_sell "
            "split across R2-triggered (Build-capped) days vs R2 non-triggered (non-gap) days."
        ),
        "r2_triggered_days": sum(gap_mask_r2),
        "r2_non_triggered_days": n - sum(gap_mask_r2),
        "r2_same_day_build_cut_reserved_fee_incl_yuan_sum": sum(r["rf"]["build_cut_reserved_yuan"] for r in r2_arr),
        "r2_build_unfilled_vs_requested_fee_incl_yuan_sum": sum(
            max(0.0, r["rf"]["build_requested_yuan"] - r["rf"]["actual_build_reserved_yuan"]) for r in r2_arr
        ),
        "e2_build_unfilled_vs_requested_fee_incl_yuan_sum": sum(
            max(0.0, r["rf"]["build_requested_yuan"] - r["rf"]["actual_build_reserved_yuan"]) for r in e2_arr
        ),
        "base_buy_ex_fee_on_r2_triggered_days": {
            "R2_yuan": sum(r2_arr[i]["base_buy"] for i in range(n) if gap_mask_r2[i]),
            "E2_yuan": sum(e2_arr[i]["base_buy"] for i in range(n) if gap_mask_r2[i]),
            "R2_minus_E2_yuan": sum(r2_arr[i]["base_buy"] - e2_arr[i]["base_buy"] for i in range(n) if gap_mask_r2[i]),
        },
        "base_buy_ex_fee_on_r2_non_triggered_days": {
            "R2_yuan": sum(r2_arr[i]["base_buy"] for i in range(n) if not gap_mask_r2[i]),
            "E2_yuan": sum(e2_arr[i]["base_buy"] for i in range(n) if not gap_mask_r2[i]),
            "R2_minus_E2_yuan": sum(r2_arr[i]["base_buy"] - e2_arr[i]["base_buy"] for i in range(n) if not gap_mask_r2[i]),
        },
        "base_buy_ex_fee_total_308": {
            "R2_yuan": sum(r["base_buy"] for r in r2_arr),
            "E2_yuan": sum(r["base_buy"] for r in e2_arr),
            "R2_minus_E2_yuan": sum(r2_arr[i]["base_buy"] - e2_arr[i]["base_buy"] for i in range(n)),
        },
        "base_sell_ex_fee_total_308": {
            "R2_yuan": sum(r["base_sell"] for r in r2_arr),
            "E2_yuan": sum(r["base_sell"] for r in e2_arr),
            "R2_minus_E2_yuan": sum(r2_arr[i]["base_sell"] - e2_arr[i]["base_sell"] for i in range(n)),
        },
        "shared_capacity_interaction_r2": {
            "days_with_shared_gain": sum(1 for r in r2_arr if int(r["rf"]["shared_build_head_slots"]) > 0),
            "shared_slots_sum": int(sum(r["rf"]["shared_build_head_slots"] for r in r2_arr)),
            "shared_raw_gain_shares_sum": sum(r["rf"]["shared_build_head_raw_gain"] for r in r2_arr),
            "head_cap_shared_gain_fee_incl_yuan_sum": sum(r["rf"]["head_cap_shared_gain_yuan"] for r in r2_arr),
        },
    }

    # 6. Dual-denominator contrasts
    contrast_defs = {
        "primary_R2_minus_E2": ("reservefirstR2_eq2_c2", "headfirstE_eq2_c2"),
        "aux_R2_minus_E3": ("reservefirstR2_eq2_c2", "headfirstE_eq2_c3"),
        "aux_R2_minus_Q2": ("reservefirstR2_eq2_c2", "equal_2_c2"),
        "aux_R2_minus_B2": ("reservefirstR2_eq2_c2", "base_only_c2"),
        "aux_E2_minus_Q2": ("headfirstE_eq2_c2", "equal_2_c2"),
        "aux_E3_minus_E2": ("headfirstE_eq2_c3", "headfirstE_eq2_c2"),
    }
    contrasts = {
        cname: compute_dual_stress_contrast(accounts, lhs, rhs, dates, masks)
        for cname, (lhs, rhs) in contrast_defs.items()
    }

    # 7. Strictly anonymous daily CSV (5 arms + crowding telemetry + dual-stress contrasts)
    csv_sha = None
    if out_csv is not None:
        out_csv_path = Path(out_csv)
        fieldnames = [
            "date", "month", "day_idx",
            "in_first_154", "in_second_154", "in_dev_ex20_ex924", "in_eval_248", "in_old_last60",
            "index2000_bp",
        ]
        for tag_rf in ("E2", "R2"):
            fieldnames.extend([
                f"{tag_rf}_rf_triggered",
                f"{tag_rf}_free_cash_fee_incl", f"{tag_rf}_target_fee_incl",
                f"{tag_rf}_build_requested_fee_incl", f"{tag_rf}_ref_build_reserved_fee_incl",
                f"{tag_rf}_actual_build_reserved_fee_incl", f"{tag_rf}_build_cut_reserved_fee_incl",
                f"{tag_rf}_ref_head_cap_fee_incl", f"{tag_rf}_actual_head_cap_fee_incl",
                f"{tag_rf}_head_cap_shared_gain_fee_incl", f"{tag_rf}_shared_build_head_slots",
                f"{tag_rf}_ref_buffer_fee_incl", f"{tag_rf}_actual_buffer_fee_incl",
                f"{tag_rf}_crowded_in_target_gap_fee_incl", f"{tag_rf}_crowded_by_build_fee_incl",
                f"{tag_rf}_free_cash_below_need_fee_incl", f"{tag_rf}_beyond_target_need_fee_incl",
            ])
        for arm in ALL_5_ARMS:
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
            ("R2_E2", "reservefirstR2_eq2_c2", "headfirstE_eq2_c2"),
            ("R2_E3", "reservefirstR2_eq2_c2", "headfirstE_eq2_c3"),
            ("R2_Q2", "reservefirstR2_eq2_c2", "equal_2_c2"),
            ("R2_B2", "reservefirstR2_eq2_c2", "base_only_c2"),
            ("E3_E2", "headfirstE_eq2_c3", "headfirstE_eq2_c2"),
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
                row_out = {
                    "date": d, "month": d[:7], "day_idx": i,
                    "in_first_154": int(masks["first_154"][i]) if mode == "full" else 0,
                    "in_second_154": int(masks["second_154"][i]) if mode == "full" else 0,
                    "in_dev_ex20_ex924": int(masks["dev_ex20_ex924"][i]) if mode == "full" else 0,
                    "in_eval_248": int(masks["eval_248"][i]) if mode == "full" else 0,
                    "in_old_last60": int(masks["old_last60"][i]) if mode == "full" else 0,
                    "index2000_bp": accounts["headfirstE_eq2_c2"][i]["index2000"] * 1e4,
                }
                for tag_rf, arm_rf in (("E2", "headfirstE_eq2_c2"), ("R2", "reservefirstR2_eq2_c2")):
                    z = accounts[arm_rf][i]["rf"]
                    row_out.update({
                        f"{tag_rf}_rf_triggered": int(z["triggered"]),
                        f"{tag_rf}_free_cash_fee_incl": z["free_cash_yuan"],
                        f"{tag_rf}_target_fee_incl": z["target_yuan"],
                        f"{tag_rf}_build_requested_fee_incl": z["build_requested_yuan"],
                        f"{tag_rf}_ref_build_reserved_fee_incl": z["ref_build_reserved_yuan"],
                        f"{tag_rf}_actual_build_reserved_fee_incl": z["actual_build_reserved_yuan"],
                        f"{tag_rf}_build_cut_reserved_fee_incl": z["build_cut_reserved_yuan"],
                        f"{tag_rf}_ref_head_cap_fee_incl": z["ref_head_cap_yuan"],
                        f"{tag_rf}_actual_head_cap_fee_incl": z["actual_head_cap_yuan"],
                        f"{tag_rf}_head_cap_shared_gain_fee_incl": z["head_cap_shared_gain_yuan"],
                        f"{tag_rf}_shared_build_head_slots": int(z["shared_build_head_slots"]),
                        f"{tag_rf}_ref_buffer_fee_incl": z["ref_buffer_yuan"],
                        f"{tag_rf}_actual_buffer_fee_incl": z["actual_buffer_yuan"],
                        f"{tag_rf}_crowded_in_target_gap_fee_incl": z["crowded_in_target_gap_yuan"],
                        f"{tag_rf}_crowded_by_build_fee_incl": z["crowded_by_build_yuan"],
                        f"{tag_rf}_free_cash_below_need_fee_incl": z["free_cash_below_need_yuan"],
                        f"{tag_rf}_beyond_target_need_fee_incl": z["beyond_target_need_yuan"],
                    })
                for arm in ALL_5_ARMS:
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
        "schema": "reservefirst-v17-report",
        "mode": mode,
        "sessions": n,
        "capital_yuan": CAP,
        "target_cash_pct": 2,
        "fee_labeling_convention": {
            "fee_incl_fields": "free_cash, target, build_requested, build_reserved, build_cut_reserved, head_cap, buffer, budget, reserved, remaining_slack, buy_spent, head_paid include buy_fee=0.00009 (含买费 0.9bp)",
            "ex_fee_fields": "entry_buy, exit_sell, base_buy, base_sell, total_stock_turnover are pure trade notional excluding exchange fees (不含费成交额)",
        },
        "dual_stress_convention": {
            "t0_two_leg": "Extra 0.5/1.0 tick or 1bp applied ONLY to T0 entry/exit stock fills",
            "all_equity_incl_base": "Extra 0.5/1.0 tick or 1bp applied to ALL stock fills (T0 + Base Build/Reduce/Repair), zero double-counting of existing impact/fees",
            "stress_sensitivity_only": True,
            "no_claim_original_price_omitted_impact": True,
            "no_double_counting_existing_impact_or_fees": True,
        },
        "verification": {
            "d5_independent_audit_reservefirst_2arms": rf_audit,
            "reused_old_ledger_shas_verified": {
                "prefund_6files": prefund_shas,
                "cashbridge_6files": cashbridge_shas,
                "headfirst_v15_7files": headfirst_shas,
                "headcash_v16_7files": headcash_shas,
            },
            "reservefirst_E2_vs_headcash_v16_reproduction_7files": e2_vs_v16_parity,
            "pilot_prefix_parity_8files": prefix_parity,
            "orders_physical_share_and_price_audit": {
                "cashbridge_B2": audit_cb,
                "prefund_Q2": audit_pf,
                "headfirst_E3": audit_hf,
                "reservefirst_E2_R2": audit_rf,
                "total_price_anomalies": total_price_anomalies,
                "total_unattributable_events": total_unattributable,
            },
        },
        "deferred_build_and_catchup_audit": deferred_catchup_audit,
        "profiles": profiles,
        "contrasts": contrasts,
        "reservefirst_daily_csv": Path(out_csv).name if out_csv else None,
        "reservefirst_daily_csv_sha256": csv_sha,
    }
    Path(out_json).write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    if mode == "full":
        r2e2 = contrasts["primary_R2_minus_E2"]["dev_308"]
        r2e3 = contrasts["aux_R2_minus_E3"]["dev_308"]
        print(json.dumps({
            "mode": mode,
            "sessions": n,
            "total_price_anomalies": total_price_anomalies,
            "total_unattributable_events": total_unattributable,
            "r2_triggered_days": deferred_catchup_audit["r2_triggered_days"],
            "r2_build_cut_reserved_e8": round(deferred_catchup_audit["r2_same_day_build_cut_reserved_fee_incl_yuan_sum"] / 1e8, 4),
            "r2_shared_capacity_days": deferred_catchup_audit["shared_capacity_interaction_r2"]["days_with_shared_gain"],
            "dev308_R2_E2_ex0_bp": round(r2e2["ex_0tick"]["mean_bp"], 4),
            "dev308_R2_E2_t0_1t_bp": round(r2e2["t0_two_leg_stress"]["ex_1_0tick"]["mean_bp"], 4),
            "dev308_R2_E2_all_1t_bp": round(r2e2["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
            "dev308_R2_E3_ex0_bp": round(r2e3["ex_0tick"]["mean_bp"], 4),
            "dev308_R2_E3_all_1t_bp": round(r2e3["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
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
    rf_root = Path(sys.argv[1])
    work_ro = Path(sys.argv[2])
    prefund_root = Path(sys.argv[3])
    cashbridge_root = Path(sys.argv[4])
    headfirst_root = Path(sys.argv[5])
    headcash_root = Path(sys.argv[6])
    mode = sys.argv[7]
    out_json = Path(sys.argv[8])
    out_csv = Path(sys.argv[9]) if len(sys.argv) > 9 and sys.argv[9] != "-" else None
    pilot_root = Path(sys.argv[10]) if len(sys.argv) > 10 else None
    build_report(rf_root, work_ro, prefund_root, cashbridge_root, headfirst_root, headcash_root, mode, out_json, out_csv, pilot_root)
