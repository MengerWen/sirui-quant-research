"""[offscale] v24：补齐缺失 20M/30M/50M base_only_c2 关单对照 B2，只读验签复用 v8 100M B2、v20 U2、v21 V2、v23 W2。

主检全 308 日 W2 - B2 整户扣基差超额（保留建仓前 20 日，0 跳与全股各腿额外 1 跳），
逐日核验精确桥接 W2 - B2 == (U2 - B2) + (V2 - U2) + (W2 - V2)，
并作初始 20 日共同拖累来源与去掉单日最大共同拖累后的方向归因（仅归因，不删主检分母）。
零新 SQL、零逐股标识外传、零调参、零按规模择优；任务区总计 <= 1.5 MiB。
"""
from collections import defaultdict
import csv
from itertools import zip_longest
import json
from pathlib import Path
from statistics import fmean
import sys

from cashfive_report import strip_private
from cashroom_report import u2_arm_name
from exitcapacity_report import max_drawdown_from_returns, series_stats
from headcash_report import EXPECTED_CASHBRIDGE_SHAS, verify_sha_map
from historylot_report import audit_arms_with_fee_split, w2_arm_name
from offscale_grid import ALL_SCALES, MISSING_B2_SCALES
from reservefirst_report import compute_dual_stress_contrast
from restorescale_report import load_arms_with_caps, write_lossless_gzip
from roomtail_report import EXPECTED_CASHROOM_SHAS, v2_arm_name
from tailcost_report import EXPECTED_ROOMTAIL_SHAS
from tickstress_report import BUY_FEE, SELL_FEE, read_projection_factors_and_limits
from verify import key, nums, read, require

EXPECTED_HISTORYLOT_SHAS = {
    "pilot": {
        "daily.csv": "720366551f59ba8593f48475c0e6fccbdd014043bbfef1a366ef82b8b4a3af0a",
        "daily.csv.cash.csv": "707f9a876b72588d0742d1cbe6a8aad16ccd3810836ac14602581669caa0b2be",
        "daily.csv.cashroom.csv": "2e6e4ef91cab43b2312beaf392af13c025b92933e5e66a58d3756d687b881dc7",
        "daily.csv.d5.csv": "74438eca064d480faa4d90201aa4f18158c19c556d19ea5c87c1c88c16c18f9a",
        "daily.csv.headfirst.csv": "3e6b367f0945ef58225ecff792077c34481aec0efc1db98ffaff2f495165c436",
        "daily.csv.historylot.csv": "f7e8d1684957db20d805db018784aadd6099f43837ae489b3ba98b5b1c24b913",
        "daily.csv.lotrestore.csv": "cfc1c01779bcc30749edae1aa5d6edf06274f3491dcc4a9920453ce9df7e501a",
        "daily.csv.orders.csv": "c70b726e8b037f9d974038d21668463fd5f1667b02576ef2c9efeb66cd08b222",
        "daily.csv.reservefirst.csv": "9ae9abfcc586ee2e2fbbaa941ffd1729c3498bc7d7ad712da6eb4a79ab850f2f",
        "daily.csv.roomtail.csv": "c21c435435ce06d7aa879c3525fa0015d14fda40a5e9195d09e363863e43716b",
        "daily.csv.sales.csv": "cfb35d210d1c51ae2450b279081377adc779fce5004a2558659a0c17aa3ac63d",
        "daily.csv.slots.csv": "1c755ad2fc4bca8f84fc18c0f77c5af2bb872c2d8eb4024d464969e37724384b",
    },
    "full": {
        "daily.csv": "5581d98d6203fe91eba16f02abee448302b2021c57cae46593abd0eaefc05010",
        "daily.csv.cash.csv": "1f03c0bfd0ba0185ffc1aa89da11b7155a6330471913f1bdc672adcb0c35bcc7",
        "daily.csv.cashroom.csv": "a04f7837d86a885f8bc55c849ea6e46c7f235ba06ca2d32e070cf34c1a7a1796",
        "daily.csv.d5.csv": "ca2a1ef83d495bfbe56a17914d243e6d46e2b9d786f45782cd0857d69c36cbdd",
        "daily.csv.headfirst.csv": "0eac23b5ecf4bcea4d59ea3c3663708538e535462133e06d49e1c8cd59c5ce2c",
        "daily.csv.historylot.csv": "49bb26d1518c7d8f8e7e254c340c516c6407e15341cd78b34437168189a99db8",
        "daily.csv.lotrestore.csv": "fe74ecf448bc95e40be56c46a55def9012f003c811dc5069091546958c77888f",
        "daily.csv.orders.csv": "9ff9b855a9f4a3ddb74f75383e02c8a3c482e8aa6ee968dda622ae55261f7371",
        "daily.csv.reservefirst.csv": "4afdbd05bc518bd06966054c79f4450897be6084f4af24bc4fa0ade4ce0da59d",
        "daily.csv.roomtail.csv": "7f4bf3b50d8f4c7e3614ab31ac56dabb5012d1bda59c9b6df8398aaa1877e930",
        "daily.csv.sales.csv": "ae1323a18240a11834eb26d056aaf71890ae8e1fbcc692517bfdb6c37a75c83b",
        "daily.csv.slots.csv": "51fa29250ed22b0454de86c8a06700dc139fd0816c85143656e79a9899cfe018",
    },
}


def b2_arm_name(tag):
    return "base_only_c2" if tag == "100m" else f"base_only_c2_{tag}"


def load_inactive_arms_with_caps(root, arm_cap_map):
    """Load inactive B2 control arms directly from daily.csv + daily.csv.d5.csv (no headfirst.csv/slots.csv needed)."""
    rows = {}
    for r in read(root / "daily.csv"):
        arm = r["arm"]
        if arm not in arm_cap_map or int(float(r["capital"])) != arm_cap_map[arm]:
            continue
        k = key(r)
        require(k not in rows, f"duplicate daily key {k}")
        rows[k] = nums(r)
    for r in read(root / "daily.csv.d5.csv"):
        arm = r["arm"]
        if arm not in arm_cap_map or int(float(r["capital"])) != arm_cap_map[arm]:
            continue
        rows[key(r)].update(nums(r))

    accounts = defaultdict(list)
    for (date, arm, cap), r in rows.items():
        acc = accounts[arm]
        prev = acc[-1]["nav"] if acc else float(cap)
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
        wf = r["base_alpha_bp"] + r["direct_bp"] + r["carry_bp"] + r["cash_drag_bp"] + r["im_net_bp"] - r["net_bp"]
        wf_ex = r["base_alpha_bp"] + r["direct_bp"] + r["carry_bp"] + r["cash_drag_bp"] + r["im_beta_bp"] - r["ex_bp"]
        require(abs(wf) < 1e-8 and abs(wf_ex) < 1e-8, f"inactive waterfall error on {(date, arm)}")
        r["slots_map"] = {}
        r["head_orders"] = r["head_fills"] = r["tail_orders"] = r["tail_fills"] = 0
        r["head_paid_fee_incl"] = r["tail_paid_fee_incl"] = 0.0
        r["hf"] = {
            "final_head_reserved": 0.0,
            "final_tail_reserved": 0.0,
            "final_active_reserved": 0.0,
            "budget": 0.0,
            "remaining_slack": 0.0,
        }
        acc.append(r)

    require(set(accounts.keys()) == set(arm_cap_map.keys()), f"missing inactive arms in {root}")
    return accounts


def verify_pilot_prefix_5files(full_root, pilot_root):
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
    require(len(matched) == 5, f"expected 5 prefix ledger files for inactive B2, got {len(matched)}")
    return matched


def offscale_slices(n):
    if n == 24:
        return {
            "pilot_24": [True] * 24,
            "warmup_20": [i < 20 for i in range(24)],
            "ready_4": [i >= 20 for i in range(24)],
        }
    require(n == 308, f"expected 24 or 308 days, got {n}")
    return {
        "dev_308": [True] * 308,
        "warmup_20": [i < 20 for i in range(308)],
        "ready_288": [i >= 20 for i in range(308)],
        "first_154": [i < 154 for i in range(308)],
        "second_154": [i >= 154 for i in range(308)],
        "old_last60": [i >= 248 for i in range(308)],
    }


def verify_daily_additive_bridge(b2_arr, u2_arr, v2_arr, w2_arr):
    """Verify W2 - B2 == (U2 - B2) + (V2 - U2) + (W2 - V2) on every day for 0t, all-1t, t0-1t & all components."""
    max_e0 = max_a1 = max_t1 = max_comp = 0.0
    for rb, ru, rv, rw in zip(b2_arr, u2_arr, v2_arr, w2_arr, strict=True):
        d_tot0 = rw["ex_bp"] - rb["ex_bp"]
        d_sum0 = (ru["ex_bp"] - rb["ex_bp"]) + (rv["ex_bp"] - ru["ex_bp"]) + (rw["ex_bp"] - rv["ex_bp"])
        max_e0 = max(max_e0, abs(d_tot0 - d_sum0))

        def _a1(r):
            return r["ex_bp"] - r["all_tick1_fee_bp"]

        def _t1(r):
            return r["ex_bp"] - r["t0_tick1_fee_bp"]

        d_tot_a1 = _a1(rw) - _a1(rb)
        d_sum_a1 = (_a1(ru) - _a1(rb)) + (_a1(rv) - _a1(ru)) + (_a1(rw) - _a1(rv))
        max_a1 = max(max_a1, abs(d_tot_a1 - d_sum_a1))

        d_tot_t1 = _t1(rw) - _t1(rb)
        d_sum_t1 = (_t1(ru) - _t1(rb)) + (_t1(rv) - _t1(ru)) + (_t1(rw) - _t1(rv))
        max_t1 = max(max_t1, abs(d_tot_t1 - d_sum_t1))

        for ck in ("direct_bp", "carry_bp", "t0_bp", "base_alpha_bp", "cash_drag_bp", "im_beta_bp", "im_basis_bp"):
            ctot = rw[ck] - rb[ck]
            csum = (ru[ck] - rb[ck]) + (rv[ck] - ru[ck]) + (rw[ck] - rv[ck])
            max_comp = max(max_comp, abs(ctot - csum))

    require(max(max_e0, max_a1, max_t1, max_comp) < 1e-11,
            f"bridge conservation violated: {max_e0} {max_a1} {max_t1} {max_comp}")
    return {
        "max_ex0_bridge_err_bp": max_e0,
        "max_all1t_bridge_err_bp": max_a1,
        "max_t0_1t_bridge_err_bp": max_t1,
        "max_component_bridge_err_bp": max_comp,
    }


def analyze_warmup20_common_drag(b2_arr, u2_arr, v2_arr, w2_arr, dates):
    """Attribution-only analysis of initial 20 days (t=0..19) common drag across B2/U2/V2/W2 & direction ex worst single day."""
    wlen = min(20, len(dates))
    arms = {"B2": b2_arr[:wlen], "U2": u2_arr[:wlen], "V2": v2_arr[:wlen], "W2": w2_arr[:wlen]}

    def _a1(r):
        return r["ex_bp"] - r["all_tick1_fee_bp"]

    # Common drag day identified by B2 worst ex_bp AND by 4-arm mean worst ex_bp
    worst_b2_idx = min(range(wlen), key=lambda i: b2_arr[i]["ex_bp"])
    worst_mean_idx = min(range(wlen), key=lambda i: fmean(arr[i]["ex_bp"] for arr in arms.values()))

    def _day_snapshot(i):
        rb, rw = b2_arr[i], w2_arr[i]
        return {
            "day_idx": i,
            "date": dates[i],
            "index2000_bp": rb["index2000"] * 1e4,
            "B2_ex0_bp": rb["ex_bp"],
            "U2_ex0_bp": u2_arr[i]["ex_bp"],
            "V2_ex0_bp": v2_arr[i]["ex_bp"],
            "W2_ex0_bp": rw["ex_bp"],
            "W2_minus_B2_ex0_bp": rw["ex_bp"] - rb["ex_bp"],
            "B2_all1t_bp": _a1(rb),
            "W2_all1t_bp": _a1(rw),
            "B2_components_bp": {
                "base_alpha": rb["base_alpha_bp"],
                "cash_drag": rb["cash_drag_bp"],
                "im_beta": rb["im_beta_bp"],
                "im_basis": rb["im_basis_bp"],
            },
            "B2_opening_cash_ratio": rb["opening_cash_ratio"],
            "B2_base_buy_yuan": rb["base_buy"],
            "B2_base_fee_yuan": rb["base_fee"],
            "B2_impact_yuan": rb["impact"],
            "W2_t0_bp": rw["t0_bp"],
        }

    keep_ex_b2 = [i for i in range(wlen) if i != worst_b2_idx]
    keep_ex_mean = [i for i in range(wlen) if i != worst_mean_idx]

    def _subset_summary(idxs):
        out = {}
        for k, arr in arms.items():
            out[k] = {
                "ex0_mean_bp": fmean(arr[i]["ex_bp"] for i in idxs),
                "ex0_sum_bp": sum(arr[i]["ex_bp"] for i in idxs),
                "all1t_mean_bp": fmean(_a1(arr[i]) for i in idxs),
                "all1t_sum_bp": sum(_a1(arr[i]) for i in idxs),
                "base_alpha_mean_bp": fmean(arr[i]["base_alpha_bp"] for i in idxs),
                "cash_drag_mean_bp": fmean(arr[i]["cash_drag_bp"] for i in idxs),
                "im_beta_mean_bp": fmean(arr[i]["im_beta_bp"] for i in idxs),
                "im_basis_mean_bp": fmean(arr[i]["im_basis_bp"] for i in idxs),
                "t0_total_mean_bp": fmean(arr[i]["t0_bp"] for i in idxs),
            }
        out["W2_minus_B2"] = {
            "ex0_mean_bp": fmean(w2_arr[i]["ex_bp"] - b2_arr[i]["ex_bp"] for i in idxs),
            "all1t_mean_bp": fmean(_a1(w2_arr[i]) - _a1(b2_arr[i]) for i in idxs),
        }
        return out

    # Also compute attribution-only full-period (ex worst single warmup day) WITHOUT altering primary 308d denominator!
    full_ex_worst = [i for i in range(len(dates)) if i != worst_b2_idx]
    full_ex_worst_summary = {
        "days": len(full_ex_worst),
        "B2_ex0_mean_bp": fmean(b2_arr[i]["ex_bp"] for i in full_ex_worst),
        "W2_ex0_mean_bp": fmean(w2_arr[i]["ex_bp"] for i in full_ex_worst),
        "W2_all1t_mean_bp": fmean(_a1(w2_arr[i]) for i in full_ex_worst),
        "W2_minus_B2_ex0_mean_bp": fmean(w2_arr[i]["ex_bp"] - b2_arr[i]["ex_bp"] for i in full_ex_worst),
        "W2_minus_B2_all1t_mean_bp": fmean(_a1(w2_arr[i]) - _a1(b2_arr[i]) for i in full_ex_worst),
    }

    return {
        "attribution_only_disclaimer": "Strictly attribution of initial 20d common drag; primary dev_308 test denominator NEVER drops any day.",
        "warmup_days": wlen,
        "all_20d": _subset_summary(list(range(wlen))),
        "day0_build_snapshot": _day_snapshot(0),
        "worst_single_day_by_B2": _day_snapshot(worst_b2_idx),
        "worst_single_day_by_4arm_mean": _day_snapshot(worst_mean_idx),
        "same_worst_day_flag": (worst_b2_idx == worst_mean_idx),
        "ex_worst_single_b2_day_19d": _subset_summary(keep_ex_b2),
        "ex_worst_single_mean_day_19d": _subset_summary(keep_ex_mean),
        "days_1_to_19_ex_day0": _subset_summary(list(range(1, wlen))),
        "attribution_only_307d_ex_worst_b2_warmup_day": full_ex_worst_summary,
    }


def build_report(os_root, work_ro, cb_root, cr_root, rt_root, hl_root, mode, out_json, out_csv=None, pilot_root=None):
    os_audit = strip_private(json.loads((os_root / "d5a-metrics.json").read_bytes()))
    require(os_audit["audit"]["max_trade_date"] <= "2025-09-30", "dev cutoff")

    # 1. Verify ALL reused ledgers byte-for-byte via SHA-256 (v8 cashbridge 6f, v20 cashroom 10f, v21 roomtail 11f, v23 historylot 12f)
    cb_shas = verify_sha_map(cb_root, EXPECTED_CASHBRIDGE_SHAS[mode], "cashbridge_v8")
    cr_shas = verify_sha_map(cr_root, EXPECTED_CASHROOM_SHAS[mode], "cashroom_v20")
    rt_shas = verify_sha_map(rt_root, EXPECTED_ROOMTAIL_SHAS[mode], "roomtail_v21")
    hl_shas = verify_sha_map(hl_root, EXPECTED_HISTORYLOT_SHAS[mode], "historylot_v23")

    prefix_parity = None
    if mode == "full" and pilot_root is not None:
        prefix_parity = verify_pilot_prefix_5files(os_root, pilot_root)

    # 2. Load 3 newly simulated B2 (20M/30M/50M) + reused 100M B2 + reused all-4 U2/V2/W2
    b2_new_map = {b2_arm_name(tag): cap for tag, cap in MISSING_B2_SCALES}
    b2_100_map = {"base_only_c2": 100_000_000}
    u2_map = {u2_arm_name(tag): cap for tag, cap in ALL_SCALES}
    v2_map = {v2_arm_name(tag): cap for tag, cap in ALL_SCALES}
    w2_map = {w2_arm_name(tag): cap for tag, cap in ALL_SCALES}

    acc_b2_new = load_inactive_arms_with_caps(os_root, b2_new_map)
    acc_b2_100 = load_inactive_arms_with_caps(cb_root, b2_100_map)
    acc_u2 = load_arms_with_caps(cr_root, u2_map)
    acc_v2 = load_arms_with_caps(rt_root, v2_map)
    acc_w2 = load_arms_with_caps(hl_root, w2_map)
    accounts = {**acc_b2_new, **acc_b2_100, **acc_u2, **acc_v2, **acc_w2}

    dates = [r["date"] for r in accounts["base_only_c2"]]
    n = len(dates)
    require((mode == "pilot" and n == 24) or (mode == "full" and n == 308), f"mode/sessions {mode} {n}")
    for arm in accounts:
        require([r["date"] for r in accounts[arm]] == dates, f"date align {arm}")

    # 3. Single-pass projection read & full physical-share + separated-fee audit across ALL 16 accounts!
    n_sz = len((work_ro / "codes.txt").read_text(encoding="utf-8").split())
    factors_list, _refs, lim_dn_list, lim_up_list, _rets = read_projection_factors_and_limits(work_ro, dates, n_sz)
    proj_by_date = {d: (factors_list[i], lim_up_list[i], lim_dn_list[i]) for i, d in enumerate(dates)}

    audit_b2_new, lots_b2_new, _ = audit_arms_with_fee_split(os_root, b2_new_map, accounts, proj_by_date)
    audit_b2_100, lots_b2_100, _ = audit_arms_with_fee_split(cb_root, b2_100_map, accounts, proj_by_date)
    audit_u2, lots_u2, _ = audit_arms_with_fee_split(cr_root, u2_map, accounts, proj_by_date)
    audit_v2, lots_v2, _ = audit_arms_with_fee_split(rt_root, v2_map, accounts, proj_by_date)
    audit_w2, lots_w2, _ = audit_arms_with_fee_split(hl_root, w2_map, accounts, proj_by_date)
    lot_summaries = {**lots_b2_new, **lots_b2_100, **lots_u2, **lots_v2, **lots_w2}

    total_anom = sum(a["price_anomalies"] for a in (audit_b2_new, audit_b2_100, audit_u2, audit_v2, audit_w2))
    total_unattr = sum(a["unattributable_events"] for a in (audit_b2_new, audit_b2_100, audit_u2, audit_v2, audit_w2))
    require(total_anom == 0 and total_unattr == 0, "price anomalies or unattributable events")

    # 4. Enforce strict B2 zero-Active / zero-T0 / zero-carry / zero-unclosed invariants across ALL 4 scales!
    b2_zero_invariants = {}
    for tag, _ in ALL_SCALES:
        b2_n = b2_arm_name(tag)
        arr = accounts[b2_n]
        lb = lot_summaries[b2_n]
        for r in arr:
            require(
                r["selected_top"] == 0 and r["traded_top"] == 0
                and r["entry_buy"] == 0.0 and r["exit_sell"] == 0.0
                and r["buy_spent"] == 0.0 and r["buy_budget"] == 0.0 and r["buy_requested"] == 0.0
                and r["direct"] == 0.0 and r["carry"] == 0.0
                and r["positive_direct"] == 0.0 and r["buy_carry"] == 0.0
                and r["remaining_names"] == 0 and r["carry_abs"] == 0.0 and r["carry_open_abs"] == 0.0
                and r["t0_cash_fee_yuan"] == 0.0 and r["t0_tick1_fee_yuan"] == 0.0,
                f"B2 nonzero T0/Active invariant violated {tag} {r['date']}",
            )
        require(lb["all"]["n_lots"] == 0 and lb["terminal_unclosed_lots"] == 0, f"B2 nonzero lots {tag}")
        b2_zero_invariants[tag] = {
            "source": "reused_readonly_v8_cashbridge" if tag == "100m" else "newly_simulated_v24_offscale",
            "t0_lots": 0,
            "terminal_unclosed_lots": 0,
            "t0_cash_fee_yuan": 0.0,
            "t0_tick1_fee_yuan": 0.0,
            "zero_active_verified_all_days": True,
        }

    # 5. Slices, additive bridge, profiles, contrasts, and warmup-20 common-drag attribution
    slices = offscale_slices(n)
    scales_out = {}

    for tag, cap in ALL_SCALES:
        b2_n, u2_n, v2_n, w2_n = b2_arm_name(tag), u2_arm_name(tag), v2_arm_name(tag), w2_arm_name(tag)
        bridge_check = verify_daily_additive_bridge(accounts[b2_n], accounts[u2_n], accounts[v2_n], accounts[w2_n])
        warmup_attr = analyze_warmup20_common_drag(accounts[b2_n], accounts[u2_n], accounts[v2_n], accounts[w2_n], dates)

        profiles = {}
        for short, arm in (("B2", b2_n), ("U2", u2_n), ("V2", v2_n), ("W2", w2_n)):
            arr = accounts[arm]
            by_slice = {}
            for sk, m in slices.items():
                sub = [r for r, ok in zip(arr, m) if ok]
                sd = [d for d, ok in zip(dates, m) if ok]
                cum_ex, mdd_ex = max_drawdown_from_returns([r["ex_bp"] / 1e4 for r in sub])
                _cn, mdd_nav = max_drawdown_from_returns([r["net_bp"] / 1e4 for r in sub])
                by_slice[sk] = {
                    "ex_0tick": series_stats([r["ex_bp"] for r in sub], sd),
                    "net_0tick": series_stats([r["net_bp"] for r in sub], sd),
                    "ex_all_1_0tick": series_stats([r["ex_bp"] - r["all_tick1_fee_bp"] for r in sub], sd),
                    "ex_t0_1_0tick": series_stats([r["ex_bp"] - r["t0_tick1_fee_bp"] for r in sub], sd),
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
                    },
                    "opening_cash_ratio_mean": fmean(r["opening_cash_ratio"] for r in sub),
                    "future_contracts_mean": fmean(r["future_contracts"] for r in sub),
                    "entry_buy_ex_fee_yuan_sum": sum(r["entry_buy"] for r in sub),
                    "base_buy_ex_fee_yuan_sum": sum(r["base_buy"] for r in sub),
                    "base_sell_ex_fee_yuan_sum": sum(r["base_sell"] for r in sub),
                    "t0_same_day_fee_yuan_sum": sum(r["t0_sameday_fee_yuan"] for r in sub),
                    "t0_carry_fee_yuan_sum": sum(r["t0_carry_fee_yuan"] for r in sub),
                    "t0_cash_fee_yuan_sum": sum(r["t0_cash_fee_yuan"] for r in sub),
                    "base_fee_yuan_sum": sum(r["base_fee"] for r in sub),
                    "future_fee_yuan_sum": sum(r["future_fee"] for r in sub),
                    "impact_yuan_sum": sum(r["impact"] for r in sub),
                    "t0_tick1_fee_bp_mean": fmean(r["t0_tick1_fee_bp"] for r in sub),
                    "all_equity_tick1_fee_bp_mean": fmean(r["all_tick1_fee_bp"] for r in sub),
                }
            lb = lot_summaries[arm]
            profiles[short] = {
                "arm_name": arm,
                "by_slice": by_slice,
                "full_lot_breadth_all": lb["all"],
                "full_lot_breadth_head": lb["head"],
                "full_lot_breadth_tail": lb["tail"],
                "terminal_unclosed_lots": lb["terminal_unclosed_lots"],
                "fee_split_conservation": lb["fee_split_conservation"],
            }

        contrasts = {
            "primary_W2_minus_B2": compute_dual_stress_contrast(accounts, w2_n, b2_n, dates, slices),
            "leg1_U2_minus_B2": compute_dual_stress_contrast(accounts, u2_n, b2_n, dates, slices),
            "leg2_V2_minus_U2": compute_dual_stress_contrast(accounts, v2_n, u2_n, dates, slices),
            "leg3_W2_minus_V2": compute_dual_stress_contrast(accounts, w2_n, v2_n, dates, slices),
        }

        scales_out[tag] = {
            "capital_yuan": cap,
            "b2_zero_invariants": b2_zero_invariants[tag],
            "daily_additive_bridge_verification": bridge_check,
            "warmup_20d_common_drag_attribution": warmup_attr,
            "profiles": profiles,
            "contrasts": contrasts,
        }

    # 6. Compact strictly anonymous incremental daily CSV (B2 cols + W2-B2 & 3 bridge legs only; old tables NOT duplicated!)
    csv_info = None
    if out_csv is not None:
        out_csv_path = Path(out_csv)
        gz_path = Path(str(out_csv_path) + ".gz")
        fieldnames = [
            "date", "month", "day_idx",
            "in_warmup_20", "in_ready_288", "in_first_154", "in_second_154", "in_old_last60",
            "index2000_bp",
        ]
        for tag, _ in ALL_SCALES:
            p = f"s{tag}_B2"
            fieldnames.extend([
                f"{p}_prev_nav", f"{p}_nav", f"{p}_ex_bp", f"{p}_net_bp",
                f"{p}_base_alpha_bp", f"{p}_cash_drag_bp", f"{p}_im_beta_bp", f"{p}_im_basis_bp",
                f"{p}_future_contracts", f"{p}_opening_cash_ratio",
                f"{p}_base_buy", f"{p}_base_sell", f"{p}_base_fee", f"{p}_fut_fee",
                f"{p}_all_tick1_bp",
                f"s{tag}_W2_B2_ex0_bp", f"s{tag}_W2_B2_all1t_bp",
                f"s{tag}_U2_B2_ex0_bp", f"s{tag}_U2_B2_all1t_bp",
                f"s{tag}_V2_U2_ex0_bp", f"s{tag}_V2_U2_all1t_bp",
                f"s{tag}_W2_V2_ex0_bp", f"s{tag}_W2_V2_all1t_bp",
            ])

        def _f(val, nd=6):
            return f"{val:.{nd}f}"

        with out_csv_path.open("wt", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for i, d in enumerate(dates):
                row_out = {
                    "date": d, "month": d[:7], "day_idx": i,
                    "in_warmup_20": int(i < 20),
                    "in_ready_288": int(i >= 20),
                    "in_first_154": int(i < 154),
                    "in_second_154": int(i >= 154),
                    "in_old_last60": int(i >= 248),
                    "index2000_bp": _f(accounts["base_only_c2"][i]["index2000"] * 1e4, 6),
                }
                for tag, _ in ALL_SCALES:
                    rb = accounts[b2_arm_name(tag)][i]
                    ru = accounts[u2_arm_name(tag)][i]
                    rv = accounts[v2_arm_name(tag)][i]
                    rw = accounts[w2_arm_name(tag)][i]

                    def _a1(r):
                        return r["ex_bp"] - r["all_tick1_fee_bp"]

                    p = f"s{tag}_B2"
                    row_out.update({
                        f"{p}_prev_nav": _f(rb["prev_nav"], 2), f"{p}_nav": _f(rb["nav"], 2),
                        f"{p}_ex_bp": _f(rb["ex_bp"], 6), f"{p}_net_bp": _f(rb["net_bp"], 6),
                        f"{p}_base_alpha_bp": _f(rb["base_alpha_bp"], 6), f"{p}_cash_drag_bp": _f(rb["cash_drag_bp"], 6),
                        f"{p}_im_beta_bp": _f(rb["im_beta_bp"], 6), f"{p}_im_basis_bp": _f(rb["im_basis_bp"], 6),
                        f"{p}_future_contracts": int(rb["future_contracts"]),
                        f"{p}_opening_cash_ratio": _f(rb["opening_cash_ratio"], 6),
                        f"{p}_base_buy": _f(rb["base_buy"], 2), f"{p}_base_sell": _f(rb["base_sell"], 2),
                        f"{p}_base_fee": _f(rb["base_fee"], 4), f"{p}_fut_fee": _f(rb["future_fee"], 4),
                        f"{p}_all_tick1_bp": _f(rb["all_tick1_fee_bp"], 6),
                        f"s{tag}_W2_B2_ex0_bp": _f(rw["ex_bp"] - rb["ex_bp"], 6),
                        f"s{tag}_W2_B2_all1t_bp": _f(_a1(rw) - _a1(rb), 6),
                        f"s{tag}_U2_B2_ex0_bp": _f(ru["ex_bp"] - rb["ex_bp"], 6),
                        f"s{tag}_U2_B2_all1t_bp": _f(_a1(ru) - _a1(rb), 6),
                        f"s{tag}_V2_U2_ex0_bp": _f(rv["ex_bp"] - ru["ex_bp"], 6),
                        f"s{tag}_V2_U2_all1t_bp": _f(_a1(rv) - _a1(ru), 6),
                        f"s{tag}_W2_V2_ex0_bp": _f(rw["ex_bp"] - rv["ex_bp"], 6),
                        f"s{tag}_W2_V2_all1t_bp": _f(_a1(rw) - _a1(rv), 6),
                    })
                w.writerow(row_out)
        csv_info = write_lossless_gzip(out_csv_path, gz_path)

    report = {
        "schema": "offscale-v24-report",
        "mode": mode,
        "sessions": n,
        "capitals_yuan": [cap for _, cap in ALL_SCALES],
        "non_independence_and_scope_notice": {
            "shared_dates_not_independent": "All 4 capital tiers share the exact same 308 trading dates; MUST NOT be treated as independent samples.",
            "no_tuning_no_scale_selection": True,
            "reused_100m_b2": "100M B2 (base_only_c2) reused strictly read-only from SHA-verified v8 cashbridge; ONLY 20M/30M/50M B2 newly simulated.",
            "warmup_attribution_note": "Initial 20d common-drag and ex-worst-single-day checks are strictly attribution; primary dev_308 test retains all 308 days.",
        },
        "verification": {
            "d5_independent_audit_offscale_3arms": os_audit,
            "reused_v8_cashbridge_6files_shas_verified": cb_shas,
            "reused_v20_cashroom_10files_shas_verified": cr_shas,
            "reused_v21_roomtail_11files_shas_verified": rt_shas,
            "reused_v23_historylot_12files_shas_verified": hl_shas,
            "pilot_prefix_parity_5files": prefix_parity,
            "b2_zero_invariants": b2_zero_invariants,
            "orders_physical_share_and_fee_audit": {
                "newly_simulated_3arms_B2": audit_b2_new,
                "reused_v8_100m_B2": audit_b2_100,
                "reused_v20_U2": audit_u2,
                "reused_v21_V2": audit_v2,
                "reused_v23_W2": audit_w2,
                "total_price_anomalies": total_anom,
                "total_unattributable_events": total_unattr,
            },
        },
        "scales": scales_out,
        "daily_csv_export": csv_info,
    }
    Path(out_json).write_text(json.dumps(report, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")

    if mode == "full":
        summary = {"mode": mode, "sessions": n, "anomalies": total_anom, "unattributable": total_unattr}
        for tag, _ in ALL_SCALES:
            sc = scales_out[tag]
            wb = sc["contrasts"]["primary_W2_minus_B2"]["dev_308"]
            ub = sc["contrasts"]["leg1_U2_minus_B2"]["dev_308"]
            vu = sc["contrasts"]["leg2_V2_minus_U2"]["dev_308"]
            wv = sc["contrasts"]["leg3_W2_minus_V2"]["dev_308"]
            summary[tag] = {
                "W2_B2_308_ex0": round(wb["ex_0tick"]["mean_bp"], 4),
                "W2_B2_308_t0": round(wb["ex_0tick"]["t_hac5"], 2),
                "W2_B2_308_all1t": round(wb["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
                "W2_B2_308_t1": round(wb["all_equity_incl_base_stress"]["ex_1_0tick"]["t_hac5"], 2),
                "legs_ex0": [
                    round(ub["ex_0tick"]["mean_bp"], 4),
                    round(vu["ex_0tick"]["mean_bp"], 4),
                    round(wv["ex_0tick"]["mean_bp"], 4),
                ],
                "legs_all1t": [
                    round(ub["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
                    round(vu["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
                    round(wv["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
                ],
                "bridge_max_err": sc["daily_additive_bridge_verification"]["max_all1t_bridge_err_bp"],
                "worst_w20_date": sc["warmup_20d_common_drag_attribution"]["worst_single_day_by_B2"]["date"],
            }
        summary["csv_gz_bytes"] = csv_info["gzip_bytes"] if csv_info else None
        summary["report_json_bytes"] = Path(out_json).stat().st_size
        print(json.dumps(summary, indent=2))
    else:
        print(json.dumps({"mode": mode, "sessions": n, "pilot_verified": True, "anomalies": total_anom}))


if __name__ == "__main__":
    os_root = Path(sys.argv[1])
    work_ro = Path(sys.argv[2])
    cb_root = Path(sys.argv[3])
    cr_root = Path(sys.argv[4])
    rt_root = Path(sys.argv[5])
    hl_root = Path(sys.argv[6])
    mode = sys.argv[7]
    out_json = Path(sys.argv[8])
    out_csv = Path(sys.argv[9]) if len(sys.argv) > 9 and sys.argv[9] != "-" else None
    pilot_root = Path(sys.argv[10]) if len(sys.argv) > 10 else None
    build_report(os_root, work_ro, cb_root, cr_root, rt_root, hl_root, mode, out_json, out_csv, pilot_root)
