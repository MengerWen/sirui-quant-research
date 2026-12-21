"""[cashroom] v20 隔离臂 U2（底仓 98%/2% 目标现金 + 闲置余钱最高 3% 头部补手）完整审计、v19/v18 P2 只读验签复用、原 P2 路径同态整手可行性核验、双口径压力与无损 gzip 匿名日表。"""
from collections import defaultdict
import csv
from itertools import zip_longest
import json
from pathlib import Path
from statistics import fmean
import sys

from cashfive_report import strip_private
from cashroom_grid import ALL_SCALES
from exitcapacity_report import (
    max_drawdown_from_returns,
    series_stats,
    slice_masks,
)
from headcash_report import summarize_head_constraint, verify_sha_map
from lotrestore_report import compute_continuous_head_drift, load_lr_telemetry
from reservefirst_report import compute_dual_stress_contrast, load_rf_telemetry
from restorescale_report import (
    EXPECTED_LOTRESTORE_SHAS,
    audit_arms_orders_lots_ticks,
    load_arms_with_caps,
    write_lossless_gzip,
)
from tickstress_report import BUY_FEE, read_projection_factors_and_limits
from verify import key, read, require

TINY = 1.0e-9

EXPECTED_RESTORESCALE_SHAS = {
    "pilot": {
        "daily.csv": "5cca2b37624e02a702862f29a92589af7a6a58cda97fd0b531517b9d0782b3b9",
        "daily.csv.cash.csv": "98c3b2e0a913f722ed862c6b14f5660896a928352b95cab9c5c58af0fdb66b9a",
        "daily.csv.d5.csv": "fbc2657522f53be282e1f4e16260c1e2da18fb716807ff21f0cd76f2e9e0b279",
        "daily.csv.headfirst.csv": "04c1cb8876c41a24473f47e9a176dfba80d1325c50ab107596e33db5284ff972",
        "daily.csv.lotrestore.csv": "1eb135260dad644748c71ed9d9e60af6503ca2bd35814f4c0b53316fecf68776",
        "daily.csv.orders.csv": "828c593ca35349451cbe5f24e55c434e2d4d95db0cbffc48488bdc98540ffb26",
        "daily.csv.reservefirst.csv": "4b5f31d7ad100c7865c9eea23b4d8a125f57cb4f7e409bbcd9956dcea7bf9dbe",
        "daily.csv.sales.csv": "7c1cbf11db3eaab98bd85777485010edd1eb2049e7dda20b4c0cb1fc10587526",
        "daily.csv.slots.csv": "a2e844242f1d93900e4124d2a6f02ec2b7910493e766081969f318e740346b8c",
    },
    "full": {
        "daily.csv": "2575c8f9df7af9d4664695ecf22b96862a0f4965debc75326c4f3b5e4f5d8be1",
        "daily.csv.cash.csv": "bf7503d8d4ad0f0e769c5b28b8b373e9a20b37dde9218bd5c6dfab7e5d98cd3c",
        "daily.csv.d5.csv": "8f78987beb411dbbffcd6612b1faf31533379427f5ab071cddc1ca87a41b4309",
        "daily.csv.headfirst.csv": "96707411a9472b2716962eaeebd9446d1da1eba9b37e5171be59208f71bf7985",
        "daily.csv.lotrestore.csv": "d375285475856ba2c839a189531cc5426bd267c33c2a805e20a96940f475bd91",
        "daily.csv.orders.csv": "112cc88ffbc76567014c01e69cb626cb7b43b54fb49838f615c2c65b68cc2cae",
        "daily.csv.reservefirst.csv": "cdfe5a8c6ab15deadafb278f066749ebf0343fd738bb30e74ac3292f08bd15b6",
        "daily.csv.sales.csv": "a37ff0f33a926c338a426f972e816bb346c555d661fd60c7617bc450ebfd6646",
        "daily.csv.slots.csv": "94d47450e22d2c39bfa8063ab1138295d695b9d0c92c71bcd93507a539411d3b",
    },
}

EXPECTED_THEORETICAL_EXTRA_YUAN_FULL = {
    "20m": 10857889.55,
    "30m": 19325238.00,
    "50m": 24626699.68,
    "100m": 2076.26,
}


def p2_arm_name(tag):
    return "lotrestoreP2_eq2_c2" if tag == "100m" else f"lotrestoreP2_eq2_c2_{tag}"


def u2_arm_name(tag):
    return f"cashroomU2_eq2_c2_{tag}"


def verify_pilot_prefix_10files(full_root, pilot_root):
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
    require(len(matched) == 10, f"expected 10 prefix ledger files (incl. cashroom.csv), got {len(matched)}")
    return matched


def load_cr_telemetry(cr_root):
    out = {}
    for r in read(cr_root / "daily.csv.cashroom.csv"):
        out[key(r)] = {c: (v if c in ("date", "arm") else float(v)) for c, v in r.items()}
    return out


def replay_p2_path_same_state_u2(p2_root, p2_arm, cap, p2_rows):
    """Replay exact U2 same-overnight round-robin on reused read-only P2 orders.csv & slots.csv (no re-simulation)."""
    orders_by_date = defaultdict(list)
    for o in read(p2_root / "daily.csv.orders.csv"):
        if o["arm"] != p2_arm or int(float(o["capital"])) != cap:
            continue
        if int(o["kind"]) == 3:
            orders_by_date[o["date"]].append((int(o["id"]), float(o["raw"]), float(o["limit"]), float(o["reserved"])))

    per_day = []
    tot_extra_cap = 0.0
    tot_added_res = 0.0
    tot_added_lots = 0
    extra_pos_days = addable_days = unchanged_days = sublot_zero_add_days = 0

    for r in p2_rows:
        d = r["date"]
        prev_nav = r["prev_nav"]
        t2 = 0.02 * prev_nav
        t3 = 0.03 * prev_nav
        lr = r["lr"]
        free_cash = lr["free_cash_yuan"]
        p2_base = lr["actual_p2_build_reserved_yuan"]
        p2_hcap = lr["actual_p2_head_cap_yuan"]
        p2_bud = r["hf"]["budget"]
        p2_act = lr["actual_p2_active_reserved_yuan"]
        p2_rslack = max(0.0, p2_bud - p2_act)
        uncapped = max(0.0, free_cash - p2_base)
        extra_cap = max(0.0, min(p2_hcap, uncapped, t3) - t2)

        added_lots = 0
        added_res = 0.0
        added_slots = 0
        if extra_cap > TINY:
            extra_pos_days += 1
            u2_bud = min(min(t3, uncapped), p2_hcap)
            rem = max(0.0, u2_bud - p2_act)
            slots_map = r["slots_map"]
            head_orders = orders_by_date[d]
            raws = [x[1] for x in head_orders]
            units = [x[2] * (1.0 + BUY_FEE) for x in head_orders]
            pots = []
            for pid, _raw, _lim, _res in head_orders:
                cap_j = slots_map[pid][3]
                u = _lim * (1.0 + BUY_FEE)
                pot_j = round(cap_j / u / 100.0) * 100.0 if u > 0.0 else 0.0
                pots.append(pot_j)
            touched = [False] * len(head_orders)
            while rem > 0.0:
                prog = False
                for j in range(len(head_orders)):
                    u = units[j]
                    if u <= 0.0 or raws[j] + 100.0 > pots[j] + TINY:
                        continue
                    lc = 100.0 * u
                    if lc > rem + TINY:
                        continue
                    if p2_act + added_res + lc > u2_bud + TINY:
                        continue
                    if p2_base + p2_act + added_res + lc > free_cash + TINY:
                        continue
                    raws[j] += 100.0
                    rem = max(0.0, rem - lc)
                    added_res += lc
                    added_lots += 1
                    if not touched[j]:
                        touched[j] = True
                        added_slots += 1
                    prog = True
                if not prog:
                    break
            if added_lots > 0:
                addable_days += 1
            else:
                unchanged_days += 1
                sublot_zero_add_days += 1
        else:
            unchanged_days += 1

        tot_extra_cap += extra_cap
        tot_added_res += added_res
        tot_added_lots += added_lots
        per_day.append({
            "date": d,
            "extra_cap_yuan": extra_cap,
            "p2_round_slack_yuan": p2_rslack,
            "added_lots": added_lots,
            "added_slots": added_slots,
            "added_reserved_yuan": added_res,
        })

    summary = {
        "sessions": len(p2_rows),
        "theoretical_extra_cap_fee_incl_yuan_sum": tot_extra_cap,
        "extra_cap_positive_days": extra_pos_days,
        "same_state_addable_days": addable_days,
        "same_state_unchanged_days": unchanged_days,
        "extra_pos_but_sublot_zero_add_days": sublot_zero_add_days,
        "same_state_added_lots_sum": tot_added_lots,
        "same_state_added_reserved_fee_incl_yuan_sum": tot_added_res,
        "inductive_308d_zero_add_identical_to_p2": (addable_days == 0),
    }
    return summary, per_day


def verify_and_summarize_u2_telemetry(u2_arr, mask):
    sub = [r for r, ok in zip(u2_arr, mask) if ok]
    max_err_extra = 0.0
    max_err_bud = 0.0
    max_err_act = 0.0
    max_over_cap3 = 0.0
    max_over_free = 0.0
    over_res_sum = 0
    extra_pos_days = changed_days = unchanged_days = 0

    for r in sub:
        z = r["cr"]
        exp_extra = max(0.0, min(z["p2_head_cap_yuan"], z["uncapped_free_after_base_yuan"], z["cap3_yuan"]) - z["target2_yuan"])
        max_err_extra = max(max_err_extra, abs(z["extra_budget_cap_yuan"] - exp_extra))
        exp_bud = (z["target2_yuan"] + z["extra_budget_cap_yuan"]) if int(z["extra_cap_positive"]) == 1 else z["p2_budget_yuan"]
        max_err_bud = max(max_err_bud, abs(z["u2_budget_yuan"] - exp_bud))
        max_err_act = max(max_err_act, abs(z["u2_active_reserved_yuan"] - (z["p2_active_reserved_yuan"] + z["u2_added_reserved_yuan"])))
        max_over_cap3 = max(max_over_cap3, z["u2_active_reserved_yuan"] - z["cap3_yuan"])
        max_over_free = max(max_over_free, (z["p2_base_cash_yuan"] + z["u2_active_reserved_yuan"]) - z["free_cash_yuan"])
        over_res_sum += int(z["active_over_reserved"])
        if int(z["extra_cap_positive"]) == 1:
            extra_pos_days += 1
        if int(z["u2_orders_changed"]) == 1:
            changed_days += 1
            require(int(z["u2_added_lots"]) > 0 and z["u2_added_reserved_yuan"] > 0.0, f"changed day 0 lots {r['date']}")
        else:
            unchanged_days += 1
            require(int(z["u2_added_lots"]) == 0 and z["u2_added_reserved_yuan"] == 0.0, f"unchanged day >0 lots {r['date']}")

    require(max_err_extra < 1e-4, f"extra err {max_err_extra}")
    require(max_err_bud < 1e-4, f"u2 bud err {max_err_bud}")
    require(max_err_act < 1e-4, f"u2 act err {max_err_act}")
    require(max_over_cap3 <= 1e-5 and max_over_free <= 1e-5 and over_res_sum == 0, f"cap3/free/over_res err")

    return {
        "sessions": len(sub),
        "extra_cap_positive_days": extra_pos_days,
        "u2_orders_changed_days": changed_days,
        "u2_orders_unchanged_days": unchanged_days,
        "extra_budget_cap_fee_incl_yuan_sum": sum(r["cr"]["extra_budget_cap_yuan"] for r in sub),
        "u2_added_lots_sum": int(sum(r["cr"]["u2_added_lots"] for r in sub)),
        "u2_added_slots_sum": int(sum(r["cr"]["u2_added_slots"] for r in sub)),
        "u2_new_slots_from_zero_sum": int(sum(r["cr"]["u2_new_slots_from_zero"] for r in sub)),
        "u2_added_reserved_fee_incl_yuan_sum": sum(r["cr"]["u2_added_reserved_yuan"] for r in sub),
        "u2_remaining_slack_fee_incl_yuan_sum": sum(r["cr"]["u2_remaining_slack_yuan"] for r in sub),
        "identity_max_abs_errors": {
            "extra_cap_formula": max_err_extra,
            "u2_budget_formula": max_err_bud,
            "u2_active_eq_p2_plus_added": max_err_act,
            "max_over_cap3_yuan": max_over_cap3,
            "max_over_free_cash_yuan": max_over_free,
            "active_over_reserved_sum": over_res_sum,
        },
    }


def build_report(cr_root, work_ro, restorescale_root, lotrestore_root, mode, out_json, out_csv=None, pilot_root=None):
    cr_audit = json.loads((cr_root / "d5a-metrics.json").read_bytes())["audit"]
    require(cr_audit["accounts"] == 4, "cashroom run grid has 4 U2 accounts")

    # 1. Verify ALL 9 v19 restorescale SHAs (P2 20M/30M/50M) and ALL 9 v18 lotrestore SHAs (P2 100M)!
    rs_shas = verify_sha_map(restorescale_root, EXPECTED_RESTORESCALE_SHAS[mode], "restorescale_v19_p2")
    lr_shas = verify_sha_map(lotrestore_root, EXPECTED_LOTRESTORE_SHAS[mode], "lotrestore_v18_p2")
    prefix_parity = verify_pilot_prefix_10files(cr_root, pilot_root) if (mode == "full" and pilot_root is not None) else None

    # 2. Load 4 reused P2 accounts + 4 newly simulated U2 accounts
    p2_rs_map = {p2_arm_name(tag): cap for tag, cap in ALL_SCALES if tag != "100m"}
    p2_lr_map = {p2_arm_name("100m"): 100_000_000}
    u2_cr_map = {u2_arm_name(tag): cap for tag, cap in ALL_SCALES}

    acc_p2_rs = load_arms_with_caps(restorescale_root, p2_rs_map)
    acc_p2_lr = load_arms_with_caps(lotrestore_root, p2_lr_map)
    acc_u2_cr = load_arms_with_caps(cr_root, u2_cr_map)

    rf_rs, lr_rs = load_rf_telemetry(restorescale_root), load_lr_telemetry(restorescale_root)
    rf_lr, lr_lr = load_rf_telemetry(lotrestore_root), load_lr_telemetry(lotrestore_root)
    rf_cr, lr_cr, cr_tel = load_rf_telemetry(cr_root), load_lr_telemetry(cr_root), load_cr_telemetry(cr_root)

    for arm, cap in p2_rs_map.items():
        for r in acc_p2_rs[arm]:
            r["rf"] = rf_rs[r["date"], arm, cap]
            r["lr"] = lr_rs[r["date"], arm, cap]
    for arm, cap in p2_lr_map.items():
        for r in acc_p2_lr[arm]:
            r["rf"] = rf_lr[r["date"], arm, cap]
            r["lr"] = lr_lr[r["date"], arm, cap]
    for arm, cap in u2_cr_map.items():
        for r in acc_u2_cr[arm]:
            r["rf"] = rf_cr[r["date"], arm, cap]
            r["lr"] = lr_cr[r["date"], arm, cap]
            r["cr"] = cr_tel[r["date"], arm, cap]

    accounts = {**acc_p2_rs, **acc_p2_lr, **acc_u2_cr}
    require(len(accounts) == 8, "all 8 continuous accounts loaded (4 scales x P2/U2)")

    dates = [r["date"] for r in accounts[p2_arm_name("100m")]]
    n = len(dates)
    require((mode == "pilot" and n == 24) or (mode == "full" and n == 308), f"mode/sessions {mode} {n}")
    for arm, arr in accounts.items():
        require([r["date"] for r in arr] == dates, f"calendar mismatch on {arm}")

    # 3. Single-pass projection read + physical-share, fee, price & lot-breadth audit across all 8 accounts
    n_sz = len((work_ro / "codes.txt").read_text(encoding="utf-8").split())
    factors_list, _refs, lim_dn_list, lim_up_list, _rets = read_projection_factors_and_limits(work_ro, dates, n_sz)
    proj_by_date = {d: (factors_list[i], lim_up_list[i], lim_dn_list[i]) for i, d in enumerate(dates)}

    audit_p2_rs, lots_p2_rs = audit_arms_orders_lots_ticks(restorescale_root, p2_rs_map, accounts, proj_by_date)
    audit_p2_lr, lots_p2_lr = audit_arms_orders_lots_ticks(lotrestore_root, p2_lr_map, accounts, proj_by_date)
    audit_u2_cr, lots_u2_cr = audit_arms_orders_lots_ticks(cr_root, u2_cr_map, accounts, proj_by_date)
    lot_summaries = {**lots_p2_rs, **lots_p2_lr, **lots_u2_cr}
    total_price_anomalies = audit_p2_rs["price_anomalies"] + audit_p2_lr["price_anomalies"] + audit_u2_cr["price_anomalies"]
    total_unattributable = audit_p2_rs["unattributable_events"] + audit_p2_lr["unattributable_events"] + audit_u2_cr["unattributable_events"]
    require(total_price_anomalies == 0 and total_unattributable == 0, "price/unattributable audit failed")

    masks = slice_masks(dates)

    # 4. Per-scale summaries: P2-path same-state feasibility, U2 continuous telemetry, profiles, U2-P2 contrasts, drift
    scales_out = {}
    p2_replay_by_scale = {}
    for tag, cap in ALL_SCALES:
        p2_n = p2_arm_name(tag)
        u2_n = u2_arm_name(tag)
        p2_src = lotrestore_root if tag == "100m" else restorescale_root

        p2_feas, p2_per_day = replay_p2_path_same_state_u2(p2_src, p2_n, cap, accounts[p2_n])
        p2_replay_by_scale[tag] = p2_per_day
        if mode == "full":
            exp_th = EXPECTED_THEORETICAL_EXTRA_YUAN_FULL[tag]
            require(
                abs(p2_feas["theoretical_extra_cap_fee_incl_yuan_sum"] - exp_th) < 0.015,
                f"{tag} theoretical extra mismatch: {p2_feas['theoretical_extra_cap_fee_incl_yuan_sum']:.2f} vs {exp_th}",
            )

        # Cross-check C++ vs Python replay on every day where U2 overnight NAV & cash equal P2!
        same_ov_checked = 0
        max_same_ov_err = 0.0
        for i in range(n):
            rp, ru = accounts[p2_n][i], accounts[u2_n][i]
            if abs(ru["prev_nav"] - rp["prev_nav"]) < 1e-6 and abs(ru["opening_cash"] - rp["opening_cash"]) < 1e-6:
                same_ov_checked += 1
                pd = p2_per_day[i]
                cr = ru["cr"]
                max_same_ov_err = max(
                    max_same_ov_err,
                    abs(cr["extra_budget_cap_yuan"] - pd["extra_cap_yuan"]),
                    abs(cr["u2_added_reserved_yuan"] - pd["added_reserved_yuan"]),
                    abs(int(cr["u2_added_lots"]) - pd["added_lots"]),
                )
        require(same_ov_checked >= 1 and max_same_ov_err < 1e-4, f"{tag} C++ vs Python same-overnight replay mismatch {max_same_ov_err}")
        p2_feas["same_overnight_cpp_python_days_checked"] = same_ov_checked
        p2_feas["same_overnight_cpp_python_max_err"] = max_same_ov_err

        # If 0 addable days on P2 path (inductive proof), verify continuous U2 == P2 on all 308 days!
        cont_nav_max_diff = max(abs(accounts[u2_n][i]["nav"] - accounts[p2_n][i]["nav"]) for i in range(n))
        cont_ex_max_diff = max(abs(accounts[u2_n][i]["ex_bp"] - accounts[p2_n][i]["ex_bp"]) for i in range(n))
        if p2_feas["inductive_308d_zero_add_identical_to_p2"]:
            require(cont_nav_max_diff < 1e-6 and cont_ex_max_diff < 1e-9, f"{tag} inductive zero-add violated")
        p2_feas["continuous_u2_vs_p2_nav_max_abs_diff_yuan"] = cont_nav_max_diff
        p2_feas["continuous_u2_vs_p2_ex_max_abs_diff_bp"] = cont_ex_max_diff

        u2_id = {sname: verify_and_summarize_u2_telemetry(accounts[u2_n], m) for sname, m in masks.items()}

        profiles = {}
        for short, arm in (("P2", p2_n), ("U2", u2_n)):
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
                    "ending_nav_last_yuan": sub[-1]["nav"],
                    "ex": series_stats([r["ex_bp"] for r in sub], sdates),
                    "net": series_stats([r["net_bp"] for r in sub], sdates),
                    "cum_ex_excess": cum_ex,
                    "ex_max_drawdown": mdd_ex,
                    "nav_max_drawdown": mdd_nav,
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
                    "base_buy_ex_fee_yuan_sum": sum(r["base_buy"] for r in sub),
                    "base_sell_ex_fee_yuan_sum": sum(r["base_sell"] for r in sub),
                    "t0_fee_yuan_sum": sum(r["cost_yuan"] for r in sub),
                    "base_fee_yuan_sum": sum(r["base_fee"] for r in sub),
                    "future_fee_yuan_sum": sum(r["future_fee"] for r in sub),
                    "impact_yuan_sum": sum(r["impact"] for r in sub),
                    "t0_tick1_fee_bp_mean": fmean(r["t0_tick1_fee_bp"] for r in sub),
                    "all_equity_tick1_fee_bp_mean": fmean(r["all_tick1_fee_bp"] for r in sub),
                    "budget_and_head_constraint_fee_incl": summarize_head_constraint(arr, m),
                }
            lb = strip_private(lot_summaries[arm])
            profiles[short] = {
                "arm_name": arm,
                "by_slice": by_slice,
                "full_lot_breadth_all": lb["all"],
                "terminal_unclosed_lots": lb["terminal_unclosed_lots"],
                "unattributable_residual_yuan": lb["unattributable_residual_yuan"],
            }

        contrasts = {
            "primary_U2_minus_P2": compute_dual_stress_contrast(accounts, u2_n, p2_n, dates, masks),
        }
        drift = compute_continuous_head_drift(accounts[u2_n], accounts[p2_n], lot_summaries[u2_n], lot_summaries[p2_n])
        scales_out[tag] = {
            "capital_yuan": cap,
            "p2_source": "reused_readonly_v18_lotrestore" if tag == "100m" else "reused_readonly_v19_restorescale",
            "p2_path_same_state_feasibility": p2_feas,
            "u2_continuous_telemetry": u2_id,
            "continuous_head_drift_U2_vs_P2": drift,
            "profiles": profiles,
            "contrasts": contrasts,
        }

    # 5. Strictly anonymous daily CSV (uncompressed kept on server + lossless gzip for <= 2 MiB export)
    csv_info = None
    if out_csv is not None:
        out_csv_path = Path(out_csv)
        gz_path = Path(str(out_csv_path) + ".gz")
        fieldnames = [
            "date", "month", "day_idx",
            "in_first_154", "in_second_154", "in_dev_ex20_ex924", "in_eval_248", "in_old_last60",
            "index2000_bp",
        ]
        for tag, _cap in ALL_SCALES:
            # Per-scale P2-path same-state feasibility + U2 continuous budget/extra/add telemetry
            fieldnames.extend([
                f"s{tag}_p2path_extra_cap_fee_incl",
                f"s{tag}_p2path_added_lots",
                f"s{tag}_p2path_added_res_fee_incl",
                f"s{tag}_U2_extra_pos",
                f"s{tag}_U2_changed",
                f"s{tag}_U2_free_cash_fee_incl",
                f"s{tag}_U2_p2_base_res_fee_incl",
                f"s{tag}_U2_extra_cap_fee_incl",
                f"s{tag}_U2_added_lots",
                f"s{tag}_U2_added_res_fee_incl",
                f"s{tag}_U2_rem_slack_fee_incl",
            ])
            for short in ("P2", "U2"):
                p = f"s{tag}_{short}"
                fieldnames.extend([
                    f"{p}_prev_nav", f"{p}_nav", f"{p}_ex_bp", f"{p}_net_bp",
                    f"{p}_t0_direct_bp", f"{p}_t0_carry_bp", f"{p}_base_alpha_bp", f"{p}_cash_drag_bp",
                    f"{p}_im_beta_bp", f"{p}_im_basis_bp", f"{p}_future_contracts", f"{p}_opening_cash_ratio",
                    f"{p}_buffer_fee_incl", f"{p}_head_cap_fee_incl", f"{p}_budget_fee_incl", f"{p}_head_res_fee_incl",
                    f"{p}_entry_buy_ex_fee", f"{p}_buy_spent_fee_incl", f"{p}_base_buy_ex_fee", f"{p}_base_sell_ex_fee",
                    f"{p}_t0_fee_yuan", f"{p}_base_fee_yuan", f"{p}_future_fee_yuan",
                    f"{p}_t0_tick1_fee_bp", f"{p}_t0_bp1_fee_bp",
                    f"{p}_all_tick1_fee_bp", f"{p}_all_bp1_fee_bp",
                ])
            p = f"s{tag}_U2_P2"
            fieldnames.extend([
                f"{p}_ex0_bp", f"{p}_net0_bp",
                f"{p}_t0_ex0_5t_bp", f"{p}_t0_ex1_0t_bp", f"{p}_t0_ex1_0bp_bp",
                f"{p}_all_ex0_5t_bp", f"{p}_all_ex1_0t_bp", f"{p}_all_ex1_0bp_bp",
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
                    "index2000_bp": accounts[p2_arm_name("100m")][i]["index2000"] * 1e4,
                }
                for tag, _cap in ALL_SCALES:
                    p2_n = p2_arm_name(tag)
                    u2_n = u2_arm_name(tag)
                    rp = p2_replay_by_scale[tag][i]
                    crz = accounts[u2_n][i]["cr"]
                    row_out.update({
                        f"s{tag}_p2path_extra_cap_fee_incl": rp["extra_cap_yuan"],
                        f"s{tag}_p2path_added_lots": rp["added_lots"],
                        f"s{tag}_p2path_added_res_fee_incl": rp["added_reserved_yuan"],
                        f"s{tag}_U2_extra_pos": int(crz["extra_cap_positive"]),
                        f"s{tag}_U2_changed": int(crz["u2_orders_changed"]),
                        f"s{tag}_U2_free_cash_fee_incl": crz["free_cash_yuan"],
                        f"s{tag}_U2_p2_base_res_fee_incl": crz["p2_base_cash_yuan"],
                        f"s{tag}_U2_extra_cap_fee_incl": crz["extra_budget_cap_yuan"],
                        f"s{tag}_U2_added_lots": int(crz["u2_added_lots"]),
                        f"s{tag}_U2_added_res_fee_incl": crz["u2_added_reserved_yuan"],
                        f"s{tag}_U2_rem_slack_fee_incl": crz["u2_remaining_slack_yuan"],
                    })
                    for short, arm in (("P2", p2_n), ("U2", u2_n)):
                        p = f"s{tag}_{short}"
                        r = accounts[arm][i]
                        hf = r["hf"]
                        row_out.update({
                            f"{p}_prev_nav": r["prev_nav"], f"{p}_nav": r["nav"],
                            f"{p}_ex_bp": r["ex_bp"], f"{p}_net_bp": r["net_bp"],
                            f"{p}_t0_direct_bp": r["direct_bp"], f"{p}_t0_carry_bp": r["carry_bp"],
                            f"{p}_base_alpha_bp": r["base_alpha_bp"], f"{p}_cash_drag_bp": r["cash_drag_bp"],
                            f"{p}_im_beta_bp": r["im_beta_bp"], f"{p}_im_basis_bp": r["im_basis_bp"],
                            f"{p}_future_contracts": r["future_contracts"], f"{p}_opening_cash_ratio": r["opening_cash_ratio"],
                            f"{p}_buffer_fee_incl": hf["buffer_yuan"], f"{p}_head_cap_fee_incl": hf["head_cap_yuan"],
                            f"{p}_budget_fee_incl": hf["budget"], f"{p}_head_res_fee_incl": hf["final_head_reserved"],
                            f"{p}_entry_buy_ex_fee": r["entry_buy"], f"{p}_buy_spent_fee_incl": r["buy_spent"],
                            f"{p}_base_buy_ex_fee": r["base_buy"], f"{p}_base_sell_ex_fee": r["base_sell"],
                            f"{p}_t0_fee_yuan": r["cost_yuan"], f"{p}_base_fee_yuan": r["base_fee"],
                            f"{p}_future_fee_yuan": r["future_fee"],
                            f"{p}_t0_tick1_fee_bp": r["t0_tick1_fee_bp"], f"{p}_t0_bp1_fee_bp": r["t0_bp1_fee_bp"],
                            f"{p}_all_tick1_fee_bp": r["all_tick1_fee_bp"], f"{p}_all_bp1_fee_bp": r["all_bp1_fee_bp"],
                        })
                    la, ra = accounts[u2_n][i], accounts[p2_n][i]
                    exd = la["ex_bp"] - ra["ex_bp"]
                    t0_t1d = la["t0_tick1_fee_bp"] - ra["t0_tick1_fee_bp"]
                    t0_b1d = la["t0_bp1_fee_bp"] - ra["t0_bp1_fee_bp"]
                    all_t1d = la["all_tick1_fee_bp"] - ra["all_tick1_fee_bp"]
                    all_b1d = la["all_bp1_fee_bp"] - ra["all_bp1_fee_bp"]
                    p = f"s{tag}_U2_P2"
                    row_out.update({
                        f"{p}_ex0_bp": exd,
                        f"{p}_net0_bp": la["net_bp"] - ra["net_bp"],
                        f"{p}_t0_ex0_5t_bp": exd - 0.5 * t0_t1d,
                        f"{p}_t0_ex1_0t_bp": exd - t0_t1d,
                        f"{p}_t0_ex1_0bp_bp": exd - t0_b1d,
                        f"{p}_all_ex0_5t_bp": exd - 0.5 * all_t1d,
                        f"{p}_all_ex1_0t_bp": exd - all_t1d,
                        f"{p}_all_ex1_0bp_bp": exd - all_b1d,
                    })
                w.writerow(row_out)
        csv_info = write_lossless_gzip(out_csv_path, gz_path)

    report = {
        "schema": "cashroom-v20-report",
        "mode": mode,
        "sessions": n,
        "capitals_yuan": [cap for _, cap in ALL_SCALES],
        "base_stock_target": 0.98,
        "target_cash_pct": 2,
        "u2_intraday_head_cap_pct": 3,
        "non_independence_and_scope_notice": {
            "shared_dates_not_independent": "All 4 capital tiers share the exact same 308 trading dates and SZ CSI2000 panel; MUST NOT be treated as independent samples.",
            "no_scale_selection": "Implementation evidence only; zero parameter tuning and zero scale selection.",
            "isolated_u2_only": "Existing baselines and P2 (spare_mode 0..6) assertions remain 100% untouched; P2 reused strictly read-only from SHA-verified v19/v18 ledgers.",
        },
        "fee_labeling_convention": {
            "fee_incl_fields": "free_cash, p2_base_res, head_cap, buffer, budget, head_res, extra_cap, added_res, rem_slack, buy_spent include buy_fee=0.00009 (含买费 0.9bp)",
            "ex_fee_fields": "entry_buy, exit_sell, base_buy, base_sell are pure trade notional excluding exchange fees (不含费成交额)",
        },
        "dual_stress_convention": {
            "t0_two_leg": "Extra 0.5/1.0 tick or 1bp applied ONLY to T0 entry/exit stock fills",
            "all_equity_incl_base": "Extra 0.5/1.0 tick or 1bp applied to ALL stock fills (T0 + Base Build/Reduce/Repair), zero double-counting",
            "stress_sensitivity_only": True,
        },
        "verification": {
            "d5_independent_audit_cashroom_4arms": cr_audit,
            "reused_v19_restorescale_p2_9files_shas_verified": rs_shas,
            "reused_v18_lotrestore_p2_9files_shas_verified": lr_shas,
            "pilot_prefix_parity_10files": prefix_parity,
            "orders_physical_share_and_price_audit": {
                "newly_simulated_4arms_U2": audit_u2_cr,
                "reused_v19_P2_20m_30m_50m": audit_p2_rs,
                "reused_v18_P2_100m": audit_p2_lr,
                "total_price_anomalies": total_price_anomalies,
                "total_unattributable_events": total_unattributable,
            },
        },
        "scales": scales_out,
        "daily_csv_export": csv_info,
    }
    # Use compact JSON formatting so local export stays well below the 2 MiB hard cap!
    Path(out_json).write_text(json.dumps(report, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")

    if mode == "full":
        summary = {"mode": mode, "sessions": n, "price_anomalies": total_price_anomalies, "unattributable": total_unattributable}
        for tag, _cap in ALL_SCALES:
            sc = scales_out[tag]
            c = sc["contrasts"]["primary_U2_minus_P2"]["dev_308"]
            c1 = sc["contrasts"]["primary_U2_minus_P2"]["first_154"]
            c2 = sc["contrasts"]["primary_U2_minus_P2"]["second_154"]
            pf = sc["p2_path_same_state_feasibility"]
            u2t = sc["u2_continuous_telemetry"]["dev_308"]
            summary[tag] = {
                "p2path_th_extra": round(pf["theoretical_extra_cap_fee_incl_yuan_sum"], 2),
                "p2path_add_days": pf["same_state_addable_days"],
                "p2path_unch_days": pf["same_state_unchanged_days"],
                "p2path_add_lots": pf["same_state_added_lots_sum"],
                "u2_cont_chg_days": u2t["u2_orders_changed_days"],
                "U2_P2_ex0_308": round(c["ex_0tick"]["mean_bp"], 4),
                "U2_P2_ex0_t": round(c["ex_0tick"]["t_hac5"], 2),
                "U2_P2_all_1t_308": round(c["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
                "U2_P2_all_1t_t": round(c["all_equity_incl_base_stress"]["ex_1_0tick"]["t_hac5"], 2),
                "U2_P2_h1": round(c1["ex_0tick"]["mean_bp"], 4),
                "U2_P2_h2": round(c2["ex_0tick"]["mean_bp"], 4),
            }
        summary["csv_gzip_bytes"] = csv_info["gzip_bytes"] if csv_info else None
        summary["report_json_bytes"] = Path(out_json).stat().st_size
        print(json.dumps(summary, indent=2))
    else:
        print(json.dumps({"mode": mode, "sessions": n, "pilot_verified": True, "price_anomalies": total_price_anomalies}))


if __name__ == "__main__":
    cr_root = Path(sys.argv[1])
    work_ro = Path(sys.argv[2])
    restorescale_root = Path(sys.argv[3])
    lotrestore_root = Path(sys.argv[4])
    mode = sys.argv[5]
    out_json = Path(sys.argv[6])
    out_csv = Path(sys.argv[7]) if len(sys.argv) > 7 and sys.argv[7] != "-" else None
    pilot_root = Path(sys.argv[8]) if len(sys.argv) > 8 else None
    build_report(cr_root, work_ro, restorescale_root, lotrestore_root, mode, out_json, out_csv, pilot_root)
