"""[headcash] v16 2% vs 3% 现金档 E/F 完整对比、旧账SHA与版本一致性核验、v15 E3/F3七文件复现、E3-E2三段精确逐日桥接、头部预算约束审计、v11压力与匿名逐日表。"""
from collections import Counter, defaultdict
import csv
from itertools import zip_longest
import json
from pathlib import Path
from statistics import fmean
import sys

from cashfive_report import strip_private
from exitcapacity_report import (
    contrast_stats,
    max_drawdown_from_returns,
    series_stats,
    slice_masks,
)
from flowaccount_report import verify_baseline_shas
from headcash_grid import CAP, HEADCASH_RUN_ARMS, configs as hc_configs
from tickstress_report import (
    BUY_FEE,
    SELL_FEE,
    TICK_YUAN as TICK_SIZE,
    read_projection_factors_and_limits,
)
from verify import key, nums, read, require, sha

EPS = 1.0e-6

ALL_8_ARMS = (
    "base_only_c2",
    "equal_2_c2",
    "headfirstE_eq2_c2",
    "headfirstF_p5_c2",
    "base_only_c3",
    "equal_2_c3",
    "headfirstE_eq2_c3",
    "headfirstF_p5_c3",
)

ARM_SHORT = {
    "base_only_c2": "B2",
    "equal_2_c2": "Q2",
    "headfirstE_eq2_c2": "E2",
    "headfirstF_p5_c2": "F2",
    "base_only_c3": "B3",
    "equal_2_c3": "Q3",
    "headfirstE_eq2_c3": "E3",
    "headfirstF_p5_c3": "F3",
}

EXPECTED_CASHBRIDGE_SHAS = {
    "pilot": {
        "daily.csv": "f4d6b4bf42b2d1233a3e0e5538165c4c7ab24501012445756dc62c67117c58e4",
        "daily.csv.cash.csv": "9d02dfdbb0fc8655707e2f2ee21e88a19363b6b3c6230c391652cd65aca3ed3b",
        "daily.csv.d5.csv": "e63d11ff12062d33741c288c55ba9a0e9094a2435c041301cce4f1518e135595",
        "daily.csv.orders.csv": "b5581c7e89ff15d650c995f20626eaa6a8552d1816f085d03f8a850addd40d49",
        "daily.csv.sales.csv": "b75920e98672f10bc0bca39f4f7588b1274089c7d087885d71a2dcf21056fae8",
        "daily.csv.slots.csv": "bd77176c25432f80d15599572de532b43d43d851c56d09578800ac43690de591",
    },
    "full": {
        "daily.csv": "538b4ca6c9ef27bf3e5d0a555dc0c00f4cc842db917064448e1e69dce8743672",
        "daily.csv.cash.csv": "28932e955914c63f15f918197f07e8b8744a20237481fedb9736884b98a38674",
        "daily.csv.d5.csv": "0ad3cff1401d8d99d232df0e3097e883c27518353cdfaf597f609c4beedfbabe",
        "daily.csv.orders.csv": "5cf15e4b38d759881b5ee187d6565fd834c77bc3c3cd293376477bad58c77b63",
        "daily.csv.sales.csv": "0b1c5919f375140fc29c6a58bc4b096246dccf96e70a95c7010b3d144de363e3",
        "daily.csv.slots.csv": "8a85c6dc089777dc1386ded6ef709d61f44c9698a8716bbbea118afb5fb81a86",
    },
}

EXPECTED_HEADFIRST_SHAS = {
    "pilot": {
        "daily.csv": "87e0ee2c90d5a01737b2c9a7a5e10886935d459039f6173c1e18caae7b07d511",
        "daily.csv.cash.csv": "15c3c3dda37ed2fb5dff52b29c993aad8cba1580bd9683a428d2c036db8e1da2",
        "daily.csv.d5.csv": "1c884277ec3f882e37535e04d40ad69b9eebc9869377a6ba61288cd0885b5857",
        "daily.csv.headfirst.csv": "8ef92738e6591cbd63f4bbb252742acea57770a4a78ff4f1aebd601d12647c63",
        "daily.csv.orders.csv": "5e745a568211e19634ce6e5426e023a21cfe614045fc7bb529cd47ce37e82db4",
        "daily.csv.sales.csv": "7af42e1dc9a914b080e1c0370289b1ec8b980d60a20b2d64a7cd24f0c08c64fd",
        "daily.csv.slots.csv": "ca62552e3e7ea211d36b3361ec5e5ba240e43074d0132426f2e195e1ee77f5a4",
    },
    "full": {
        "daily.csv": "0e7cb8bdb2f3e47e7a5a8f82f2767fe0a6a0728725f44159bace19154d251a35",
        "daily.csv.cash.csv": "c92044f652dda0cf84b34392a9221631dc568bd91389361e7e8a73328b9cebf3",
        "daily.csv.d5.csv": "442e3c5df979b55a4ab63394fbccc9f684a9f15efb6622cbb6e1d7e1a47a97b0",
        "daily.csv.headfirst.csv": "e1275fa78e2ee12759fca841acfba78b2aa6e8f66824d5647ad98e1e0928c3d3",
        "daily.csv.orders.csv": "da4894ce413156171125d367fb460c00797cdb63196a5370e05a9d42b935a903",
        "daily.csv.sales.csv": "f5cc55629595d22e79e55ab303e4de2ad661ac6ed02049f5994b3dae772c148f",
        "daily.csv.slots.csv": "3b61a70258589bbffe318f5265b44c190ebf5ec3c5ce838c7aa41b9305089529",
    },
}


def verify_sha_map(root, expected_map, label):
    verified = {}
    for fname, exp in expected_map.items():
        actual = sha(root / fname)
        require(actual == exp, f"{label} SHA mismatch on {fname}: {actual} != {exp}")
        verified[fname] = actual
    return verified


def _iter_arm_lines(path, arm_name):
    with path.open("rt", encoding="utf-8", newline="") as f:
        header = next(f)
        yield header
        for line in f:
            parts = line.split(",", 3)
            if parts[1] == arm_name and int(float(parts[2])) == CAP:
                yield line


def verify_arm_parity(root_a, root_b, arm_names, files, label):
    out = {}
    for arm_name in arm_names:
        counts = {}
        for fname in files:
            n = 0
            for a_line, b_line in zip_longest(
                _iter_arm_lines(root_a / fname, arm_name),
                _iter_arm_lines(root_b / fname, arm_name),
            ):
                require(a_line == b_line, f"{label} parity mismatch {arm_name} in {fname} row {n}")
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


def load_selected_arms(root, selected_arms, has_hf_csv=False):
    sel = set(selected_arms)
    rows = {}
    for r in read(root / "daily.csv"):
        if r["arm"] not in sel or int(float(r["capital"])) != CAP:
            continue
        k = key(r)
        require(k not in rows, f"duplicate daily key {k}")
        rows[k] = nums(r)
    for r in read(root / "daily.csv.d5.csv"):
        if r["arm"] not in sel or int(float(r["capital"])) != CAP:
            continue
        rows[key(r)].update(nums(r))

    hf_tel = {}
    if has_hf_csv:
        for r in read(root / "daily.csv.headfirst.csv"):
            if r["arm"] not in sel or int(float(r["capital"])) != CAP:
                continue
            hf_tel[key(r)] = {c: (v if c in ("date", "arm") else float(v)) for c, v in r.items()}
        require(hf_tel.keys() == rows.keys(), "headfirst.csv key coverage")

    slots = defaultdict(dict)
    for r in read(root / "daily.csv.slots.csv"):
        if r["arm"] not in sel or int(float(r["capital"])) != CAP:
            continue
        g = slots[key(r)]
        i = int(r["id"])
        require(i not in g, f"duplicate slot {key(r)} {i}")
        g[i] = tuple(float(r[c]) for c in ("head", "blocked", "submitted", "capacity", "allocation", "spent"))

    # For prefund equal_2 arms without .headfirst.csv, extract active reserved from orders.csv
    orig_head_res_by_key = defaultdict(float)
    if not has_hf_csv and any(a.startswith("equal_2") for a in sel):
        for o in read(root / "daily.csv.orders.csv"):
            if o["arm"] not in sel or int(float(o["capital"])) != CAP:
                continue
            if int(o["kind"]) == 3:
                orig_head_res_by_key[key(o)] += float(o["reserved"])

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
        require(abs(wf) < 1e-8 and abs(wf_ex) < 1e-8, f"waterfall error on {(date, arm)}")

        g = slots[date, arm, cap]
        if arm.startswith("base_only"):
            require(
                not g and r["selected_top"] == 0 and r["traded_top"] == 0
                and r["entry_buy"] == 0 and r["exit_sell"] == 0 and r["direct"] == 0 and r["carry"] == 0
                and r["remaining_names"] == 0 and r["carry_abs"] == 0,
                f"base_only invariant violated on {(date, arm)}",
            )
            r["slots_map"] = {}
            r.update(
                head_orders=0, head_fills=0, head_paid_fee_incl=0.0,
                tail_orders=0, tail_fills=0, tail_paid_fee_incl=0.0,
            )
            r["hf"] = {
                "buffer_yuan": r["buffer_available"],
                "budget": 0.0,
                "head_cap_yuan": 0.0,
                "buffer_lt_head_cap": 0.0,
                "orig_active_reserved": 0.0,
                "orig_head_reserved": 0.0,
                "orig_tail_reserved": 0.0,
                "head_added_lots": 0.0,
                "head_added_reserved_yuan": 0.0,
                "tail_budget_yuan": 0.0,
                "tail_init_reserved_yuan": 0.0,
                "tail_added_lots": 0.0,
                "tail_added_reserved_yuan": 0.0,
                "final_head_reserved": 0.0,
                "final_tail_reserved": 0.0,
                "final_active_reserved": 0.0,
                "remaining_slack": 0.0,
                "e_vs_c_diff_slots": 0.0,
            }
        else:
            require(len(g) == r["selected_top"], f"slot count {(date, arm)}")
            require(abs(sum(v[5] for v in g.values()) - r["buy_spent"]) < 1e-6, f"spent sum {(date, arm)}")
            require(sum(v[5] > 0 for v in g.values()) == r["traded_top"], f"traded_top sum {(date, arm)}")
            r["slots_map"] = g
            for tag, flag in (("head", 1), ("tail", 0)):
                part = [v for v in g.values() if v[0] == flag]
                r[f"{tag}_orders"] = sum(1 for v in part if v[2] > 0)
                r[f"{tag}_fills"] = sum(1 for v in part if v[5] > 0)
                r[f"{tag}_paid_fee_incl"] = sum(v[5] for v in part)
            if has_hf_csv:
                hf = hf_tel[date, arm, cap]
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
                alloc_sum = sum(v[4] for v in g.values())
                require(abs(alloc_sum - hf["final_active_reserved"]) < 1e-4 and alloc_sum <= r["buy_budget"] + 1e-5, f"{arm} alloc sum")
                r["hf"] = hf
            else:
                # Reused prefund equal_2_c2 / equal_2_c3
                alloc_sum = sum(v[4] for v in g.values())
                require(abs(alloc_sum - r["buy_budget"]) < 1e-6, f"{arm} alloc sum")
                hcap = sum(v[3] for v in g.values() if v[0] == 1)
                hres = orig_head_res_by_key[date, arm, cap]
                buf = r["buffer_available"]
                bud = r["buy_budget"]
                r["hf"] = {
                    "buffer_yuan": buf,
                    "budget": bud,
                    "head_cap_yuan": hcap,
                    "buffer_lt_head_cap": 1.0 if (buf + 1e-9 < hcap) else 0.0,
                    "orig_active_reserved": hres,
                    "orig_head_reserved": hres,
                    "orig_tail_reserved": 0.0,
                    "head_added_lots": 0.0,
                    "head_added_reserved_yuan": 0.0,
                    "tail_budget_yuan": 0.0,
                    "tail_init_reserved_yuan": 0.0,
                    "tail_added_lots": 0.0,
                    "tail_added_reserved_yuan": 0.0,
                    "final_head_reserved": hres,
                    "final_tail_reserved": 0.0,
                    "final_active_reserved": hres,
                    "remaining_slack": max(0.0, bud - hres),
                    "e_vs_c_diff_slots": 0.0,
                }
        acc.append(r)

    return accounts


def audit_selected_arms_orders_lots_ticks(root, selected_arms, accounts, proj_by_date):
    sel = set(selected_arms)
    daily = {}
    for arm in selected_arms:
        for r in accounts[arm]:
            daily[r["date"], arm] = r
            r["t0_tick1_fee_yuan"] = 0.0
            r["t0_tick1_px_yuan"] = 0.0
            r["t0_bp1_fee_yuan"] = 0.0
            r["all_tick1_fee_yuan"] = 0.0
            r["all_bp1_fee_yuan"] = 0.0

    w0_kinds = defaultdict(list)
    order_counts = Counter()
    max_over_yuan = 0.0
    last_k = None
    phase = -1
    resources = {}
    for order in read(root / "daily.csv.orders.csv"):
        arm = order["arm"]
        if arm not in sel or int(float(order["capital"])) != CAP:
            continue
        k = (order["date"], arm)
        if k != last_k:
            resources.clear()
            phase = -1
            last_k = k
        kind, i = int(order["kind"]), int(order["id"])
        require(phase <= kind <= 3, f"order phase {k}")
        phase = kind
        raw, upper, committed, old, hist, depth, budget, filled, flow = (
            float(order[s]) for s in ("raw", "limit", "reserved", "old", "history", "depth", "allocation", "filled", "flow")
        )
        buy = kind >= 2
        require(raw % 100 == 0 and raw >= 0 and 0 <= filled <= raw + EPS and (raw == 0 or upper > 0), f"integer lot {k}")
        require(kind == 2 or raw <= old + EPS, f"old cap {k}")
        gross = raw * upper
        require(gross <= min(hist, depth) + EPS, f"hist/depth cap {k}")
        if i in resources:
            require(all(abs(a - b) < EPS for a, b in zip(resources[i], (old, hist, depth))), f"shared res {k}")
        resources[i] = (old - (raw if kind != 2 else 0.0), hist - gross, depth - gross)
        require(abs(committed - (gross * (1.0 + BUY_FEE) if buy else 0.0)) < EPS and committed <= budget + EPS, f"committed {k}")
        max_over_yuan = max(max_over_yuan, -flow - committed)
        require(-flow <= committed + EPS and (flow == 0.0) == (filled == 0.0), f"cash limit {k}")
        if raw > 0:
            order_counts["orders"] += 1
            order_counts[("repair", "reduce", "build", "active")[kind]] += 1
        if filled > 0:
            order_counts["filled"] += 1
            w0_kinds[k].append((i, int(buy), kind, int(order["head"]), filled, flow))

    w0_pos = Counter()
    max_w0_raw_err = max_fee_err = max_nonint_err = 0.0
    price_anomalies = unattributable = t0_events = base_events = 0
    open_lots = defaultdict(lambda: defaultdict(list))
    closed_lots = defaultdict(list)

    for ev in read(root / "daily.csv.cash.csv"):
        arm = ev["arm"]
        if arm not in sel or int(float(ev["capital"])) != CAP:
            continue
        d = ev["date"]
        k = (d, arm)
        r = daily[k]
        w = int(ev["window"])
        buy = int(ev["buy"])
        pid = int(ev["panel_id"])
        qty = float(ev["qty"])
        val = float(ev["value"])
        fee = float(ev["fee"])
        exp_fee = val * (BUY_FEE if buy else SELL_FEE)
        max_fee_err = max(max_fee_err, abs(fee - exp_fee))
        require(abs(fee - exp_fee) < 1e-7, f"fee mismatch {k}")

        factors, lu_arr, ld_arr = proj_by_date[d]
        fac = factors[pid]
        require(fac > 0.0, f"missing factor {d} {pid}")
        raw_t = qty * fac
        max_nonint_err = max(max_nonint_err, abs(raw_t - round(raw_t)))
        px = val / raw_t
        lu, ld = lu_arr[pid], ld_arr[pid]
        if lu > 0 and ld > 0 and (px > lu * 1.10 + 1e-6 or px < ld * 0.90 - 1e-6):
            price_anomalies += 1

        mult = (1.0 + BUY_FEE) if buy else (1.0 - SELL_FEE)
        t1_fee = raw_t * TICK_SIZE * mult
        t1_px = raw_t * TICK_SIZE
        b1_fee = val * 1.0e-4 * mult
        r["all_tick1_fee_yuan"] += t1_fee
        r["all_bp1_fee_yuan"] += b1_fee

        is_t0 = True
        head_flag = 0
        if w == 0:
            idx = w0_pos[k]
            w0_pos[k] = idx + 1
            oid, obuy, okind, ohead, ofilled, _oflow = w0_kinds[k][idx]
            require(oid == pid and obuy == buy, f"w0 mismatch {k} {idx}")
            max_w0_raw_err = max(max_w0_raw_err, abs(raw_t - ofilled))
            is_t0 = okind in (0, 3)
            head_flag = ohead
        if not is_t0:
            base_events += 1
            continue

        t0_events += 1
        r["t0_tick1_fee_yuan"] += t1_fee
        r["t0_tick1_px_yuan"] += t1_px
        r["t0_bp1_fee_yuan"] += b1_fee

        if buy == 1:
            require(w == 0, f"unexpected buy outside w=0 {k}")
            open_lots[arm][pid].append({
                "open_date": d,
                "pid": pid,
                "head": head_flag,
                "qty_rem": qty,
                "entry_yuan": val,
                "entry_flow": -val - fee,
                "exit_flow": 0.0,
                "tick1_fee_yuan": t1_fee,
                "bp1_fee_yuan": b1_fee,
                "carried": False,
            })
        else:
            rem = qty
            q = open_lots[arm][pid]
            while rem > 1e-10:
                if not q:
                    unattributable += 1
                    break
                lot = q[0]
                take = min(rem, lot["qty_rem"])
                frac = take / qty
                lot["exit_flow"] += (val - fee) * frac
                lot["tick1_fee_yuan"] += t1_fee * frac
                lot["bp1_fee_yuan"] += b1_fee * frac
                if d != lot["open_date"]:
                    lot["carried"] = True
                lot["qty_rem"] -= take
                rem -= take
                if lot["qty_rem"] <= 1e-10:
                    closed_lots[arm].append(lot)
                    q.pop(0)

    for k, lst in w0_kinds.items():
        require(w0_pos[k] == len(lst), f"unconsumed w0 orders {k}")

    lot_summaries = {}
    for arm in selected_arms:
        arr = accounts[arm]
        for r in arr:
            prev = r["prev_nav"]
            r["t0_tick1_fee_bp"] = r["t0_tick1_fee_yuan"] / prev * 1e4
            r["t0_tick1_px_bp"] = r["t0_tick1_px_yuan"] / prev * 1e4
            r["t0_bp1_fee_bp"] = r["t0_bp1_fee_yuan"] / prev * 1e4
            r["all_tick1_fee_bp"] = r["all_tick1_fee_yuan"] / prev * 1e4
            r["all_bp1_fee_bp"] = r["all_bp1_fee_yuan"] / prev * 1e4

        unclosed = [lot for q in open_lots[arm].values() for lot in q]
        lots_all = closed_lots[arm]
        ledger_t0_yuan = sum(r["positive_direct"] + r["buy_carry"] for r in arr)
        lots_pnl_yuan = sum(l["entry_flow"] + l["exit_flow"] for l in lots_all)
        if not unclosed:
            require(abs(lots_pnl_yuan - ledger_t0_yuan) < 1e-4, f"lot PnL mismatch {arm}")

        def _summarize_subset(sub_lots):
            by_0, by_05, by_10, by_bp1 = defaultdict(float), defaultdict(float), defaultdict(float), defaultdict(float)
            entry_sum = t1_sum = b1_sum = 0.0
            carried = 0
            for l in sub_lots:
                p0 = l["entry_flow"] + l["exit_flow"]
                t1 = l["tick1_fee_yuan"]
                b1 = l["bp1_fee_yuan"]
                pid = l["pid"]
                by_0[pid] += p0
                by_05[pid] += p0 - 0.5 * t1
                by_10[pid] += p0 - t1
                by_bp1[pid] += p0 - b1
                entry_sum += l["entry_yuan"]
                t1_sum += t1
                b1_sum += b1
                if l["carried"]:
                    carried += 1

            def _br(dm):
                if not dm:
                    return dict(distinct=0, pos=0, neg=0, pos_rate=0.0, top1=0.0, top10=0.0, ex_top10=0.0, net_pnl_yuan=0.0)
                vals = sorted(dm.values(), reverse=True)
                tot = sum(vals)
                t10 = sum(vals[:10])
                pos = sum(1 for v in vals if v > 0)
                return dict(distinct=len(vals), pos=pos, neg=sum(1 for v in vals if v < 0),
                            pos_rate=pos / len(vals), top1=vals[0], top10=t10, ex_top10=tot - t10, net_pnl_yuan=tot)

            p0_tot = sum(by_0.values())
            return {
                "n_lots": len(sub_lots),
                "carried_lots": carried,
                "entry_yuan": entry_sum,
                "pnl_0_yuan": p0_tot,
                "ret_on_entry_bp": (p0_tot / entry_sum * 1e4) if entry_sum > 0 else 0.0,
                "tick1_fee_yuan": t1_sum,
                "bp1_fee_yuan": b1_sum,
                "breakeven_ticks_per_leg": (p0_tot / t1_sum) if t1_sum > 0 else None,
                "breakeven_bp_per_leg": (p0_tot / b1_sum) if b1_sum > 0 else None,
                "breadth_0": _br(by_0),
                "breadth_tick0_5": _br(by_05),
                "breadth_tick1_0": _br(by_10),
                "breadth_bp1_0": _br(by_bp1),
                "_pids": set(by_0.keys()),
            }

        head_lots = [l for l in lots_all if l["head"]]
        tail_lots = [l for l in lots_all if not l["head"]]
        lot_summaries[arm] = {
            "all": _summarize_subset(lots_all),
            "head": _summarize_subset(head_lots),
            "tail": _summarize_subset(tail_lots),
            "terminal_unclosed_lots": len(unclosed),
            "ledger_t0_yuan": ledger_t0_yuan,
            "unattributable_residual_yuan": abs(lots_pnl_yuan - ledger_t0_yuan),
        }

    audit_info = {
        "order_counts": dict(order_counts),
        "max_over_reserved_yuan": max_over_yuan,
        "t0_events_total": t0_events,
        "base_events_total": base_events,
        "max_w0_physical_share_err": max_w0_raw_err,
        "max_fee_err_yuan": max_fee_err,
        "max_nonint_physical_share_err": max_nonint_err,
        "price_anomalies": price_anomalies,
        "unattributable_events": unattributable,
    }
    return audit_info, lot_summaries


def compute_linear_contrast(accounts, terms, dates, masks):
    """terms: list of (sign, arm_name) e.g. [(+1, 'E3'), (-1, 'E2')] or 4-term DiD."""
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
        ex0, net0, t1d, b1d = [], [], [], []
        cd = {k: [] for k, _ in comp_cols}
        for i in idxs:
            ex0.append(sum(sgn * accounts[arm][i]["ex_bp"] for sgn, arm in terms))
            net0.append(sum(sgn * accounts[arm][i]["net_bp"] for sgn, arm in terms))
            t1d.append(sum(sgn * accounts[arm][i]["t0_tick1_fee_bp"] for sgn, arm in terms))
            b1d.append(sum(sgn * accounts[arm][i]["t0_bp1_fee_bp"] for sgn, arm in terms))
            for ck, col in comp_cols:
                cd[ck].append(sum(sgn * accounts[arm][i][col] for sgn, arm in terms))
        card = contrast_stats(ex0, net0, t1d, b1d, cd, sdates)
        card["planned_reserved_diff_fee_incl_yuan_sum"] = sum(
            sum(sgn * accounts[arm][i]["hf"]["final_active_reserved"] for sgn, arm in terms) for i in idxs
        )
        card["actual_entry_buy_diff_ex_fee_yuan_sum"] = sum(
            sum(sgn * accounts[arm][i]["entry_buy"] for sgn, arm in terms) for i in idxs
        )
        card["actual_buy_spent_diff_fee_incl_yuan_sum"] = sum(
            sum(sgn * accounts[arm][i]["buy_spent"] for sgn, arm in terms) for i in idxs
        )
        card["actual_head_paid_diff_fee_incl_yuan_sum"] = sum(
            sum(sgn * accounts[arm][i]["head_paid_fee_incl"] for sgn, arm in terms) for i in idxs
        )
        card["actual_tail_paid_diff_fee_incl_yuan_sum"] = sum(
            sum(sgn * accounts[arm][i]["tail_paid_fee_incl"] for sgn, arm in terms) for i in idxs
        )
        out[sname] = card
    return out


def summarize_head_constraint(arr, sname_mask):
    sub = [r for r, ok in zip(arr, sname_mask) if ok]
    buf_lt_days = 0
    not_sat_days = 0
    buf_shortfall = 0.0
    total_unfilled_cap = 0.0
    sublot_gap = 0.0
    for r in sub:
        hf = r["hf"]
        buf = hf["buffer_yuan"]
        hcap = hf["head_cap_yuan"]
        hbud = min(buf, hcap)
        fhr = hf["final_head_reserved"]
        if int(hf["buffer_lt_head_cap"]) == 1:
            buf_lt_days += 1
        sf = max(0.0, hcap - buf)
        buf_shortfall += sf
        unf = max(0.0, hcap - fhr)
        if unf > 1e-4:
            not_sat_days += 1
        total_unfilled_cap += unf
        sublot_gap += max(0.0, hbud - fhr)
    return {
        "sessions": len(sub),
        "buffer_lt_head_cap_days": buf_lt_days,
        "head_not_saturated_days": not_sat_days,
        "buffer_fee_incl_yuan_sum": sum(r["hf"]["buffer_yuan"] for r in sub),
        "head_cap_fee_incl_yuan_sum": sum(r["hf"]["head_cap_yuan"] for r in sub),
        "head_budget_min_buf_cap_fee_incl_yuan_sum": sum(min(r["hf"]["buffer_yuan"], r["hf"]["head_cap_yuan"]) for r in sub),
        "orig_head_reserved_fee_incl_yuan_sum": sum(r["hf"]["orig_head_reserved"] for r in sub),
        "final_head_reserved_fee_incl_yuan_sum": sum(r["hf"]["final_head_reserved"] for r in sub),
        "final_tail_reserved_fee_incl_yuan_sum": sum(r["hf"]["final_tail_reserved"] for r in sub),
        "head_buffer_shortfall_fee_incl_yuan_sum": buf_shortfall,
        "head_sublot_rounding_gap_fee_incl_yuan_sum": sublot_gap,
        "head_total_unfilled_cap_fee_incl_yuan_sum": total_unfilled_cap,
        "head_added_lots_sum": int(sum(r["hf"]["head_added_lots"] for r in sub)),
        "head_added_reserved_fee_incl_yuan_sum": sum(r["hf"]["head_added_reserved_yuan"] for r in sub),
        "tail_added_lots_sum": int(sum(r["hf"]["tail_added_lots"] for r in sub)),
        "tail_added_reserved_fee_incl_yuan_sum": sum(r["hf"]["tail_added_reserved_yuan"] for r in sub),
        "entry_buy_ex_fee_yuan_sum": sum(r["entry_buy"] for r in sub),
        "buy_spent_fee_incl_yuan_sum": sum(r["buy_spent"] for r in sub),
        "head_paid_fee_incl_yuan_sum": sum(r["head_paid_fee_incl"] for r in sub),
        "tail_paid_fee_incl_yuan_sum": sum(r["tail_paid_fee_incl"] for r in sub),
    }


def build_report(hc_root, work_ro, prefund_root, cashbridge_root, headfirst_root, mode, out_json, out_csv=None, pilot_root=None):
    hc_audit = json.loads((hc_root / "d5a-metrics.json").read_bytes())["audit"]
    require(hc_audit["accounts"] == 4, "headcash run grid has 4 accounts")

    # 1. Verify ALL reused old ledger SHAs & cross-ledger version consistency!
    prefund_shas = verify_baseline_shas(prefund_root, mode)
    cashbridge_shas = verify_sha_map(cashbridge_root, EXPECTED_CASHBRIDGE_SHAS[mode], "cashbridge")
    headfirst_shas = verify_sha_map(headfirst_root, EXPECTED_HEADFIRST_SHAS[mode], "headfirst_v15")

    files6 = (
        "daily.csv",
        "daily.csv.d5.csv",
        "daily.csv.cash.csv",
        "daily.csv.sales.csv",
        "daily.csv.slots.csv",
        "daily.csv.orders.csv",
    )
    files7 = files6 + ("daily.csv.headfirst.csv",)

    # Prove cashbridge version/calendar/unit/cash-cap identity against prefund via shared priority2_5_c2/c3
    cb_vs_prefund_parity = verify_arm_parity(
        cashbridge_root, prefund_root, ("priority2_5_c2", "priority2_5_c3"), files6, "cashbridge_vs_prefund"
    )
    # Prove 7-file bit-for-bit reproduction of v15 E3 and F3 in headcash
    hc_vs_v15_parity = verify_arm_parity(
        hc_root, headfirst_root, ("headfirstE_eq2_c3", "headfirstF_p5_c3"), files7, "headcash_vs_headfirst_v15"
    )
    prefix_parity = verify_pilot_prefix(hc_root, pilot_root) if (mode == "full" and pilot_root is not None) else None

    # 2. Load all 8 continuous accounts (reusing prefund Q2/Q3 & cashbridge B2/B3 read-only!)
    acc_cb = load_selected_arms(cashbridge_root, ("base_only_c2", "base_only_c3"), has_hf_csv=False)
    acc_pf = load_selected_arms(prefund_root, ("equal_2_c2", "equal_2_c3"), has_hf_csv=False)
    acc_hc = load_selected_arms(
        hc_root,
        ("headfirstE_eq2_c2", "headfirstF_p5_c2", "headfirstE_eq2_c3", "headfirstF_p5_c3"),
        has_hf_csv=True,
    )
    accounts = {**acc_cb, **acc_pf, **acc_hc}
    require(set(accounts.keys()) == set(ALL_8_ARMS), "all 8 accounts loaded")

    dates = [r["date"] for r in accounts["headfirstE_eq2_c3"]]
    n = len(dates)
    require((mode == "pilot" and n == 24) or (mode == "full" and n == 308), f"mode/sessions {mode} {n}")
    for arm in ALL_8_ARMS:
        require([r["date"] for r in accounts[arm]] == dates, f"calendar mismatch on {arm}")
        # Verify cash-cap / index2000 identity across all reused ledgers
        for i in range(n):
            require(
                abs(accounts[arm][i]["index2000"] - accounts["headfirstE_eq2_c3"][i]["index2000"]) < 1e-12,
                f"index2000 mismatch on {arm} day {i}",
            )

    # 3. Single-pass projection read + physical-share, fee, price & lot-breadth audit across all 8 accounts
    n_sz = len((work_ro / "codes.txt").read_text(encoding="utf-8").split())
    factors_list, _refs, lim_dn_list, lim_up_list, _rets = read_projection_factors_and_limits(work_ro, dates, n_sz)
    proj_by_date = {d: (factors_list[i], lim_up_list[i], lim_dn_list[i]) for i, d in enumerate(dates)}

    audit_cb, lots_cb = audit_selected_arms_orders_lots_ticks(cashbridge_root, ("base_only_c2", "base_only_c3"), accounts, proj_by_date)
    audit_pf, lots_pf = audit_selected_arms_orders_lots_ticks(prefund_root, ("equal_2_c2", "equal_2_c3"), accounts, proj_by_date)
    audit_hc, lots_hc = audit_selected_arms_orders_lots_ticks(
        hc_root,
        ("headfirstE_eq2_c2", "headfirstF_p5_c2", "headfirstE_eq2_c3", "headfirstF_p5_c3"),
        accounts,
        proj_by_date,
    )
    lot_summaries = {**lots_cb, **lots_pf, **lots_hc}
    total_price_anomalies = audit_cb["price_anomalies"] + audit_pf["price_anomalies"] + audit_hc["price_anomalies"]
    total_unattributable = audit_cb["unattributable_events"] + audit_pf["unattributable_events"] + audit_hc["unattributable_events"]
    require(total_price_anomalies == 0 and total_unattributable == 0, "price/unattributable audit failed")

    # 4. Verify exact algebraic daily bridge identity:
    #    E3 - E2 == (B3 - B2) + [(Q3 - B3) - (Q2 - B2)] + [(E3 - Q3) - (E2 - Q2)]
    max_bridge_err = 0.0
    for i in range(n):
        b2, q2, e2, _f2, b3, q3, e3, _f3 = (accounts[a][i] for a in ALL_8_ARMS)
        for col in ("ex_bp", "net_bp", "direct_bp", "carry_bp", "base_alpha_bp", "cash_drag_bp", "im_beta_bp", "im_basis_bp", "t0_tick1_fee_bp", "t0_bp1_fee_bp"):
            lhs = e3[col] - e2[col]
            rhs = (b3[col] - b2[col]) + ((q3[col] - b3[col]) - (q2[col] - b2[col])) + ((e3[col] - q3[col]) - (e2[col] - q2[col]))
            max_bridge_err = max(max_bridge_err, abs(lhs - rhs))
    require(max_bridge_err < 1e-11, f"exact daily bridge identity error {max_bridge_err}")

    masks = slice_masks(dates)

    # 5. Profiles for all 8 continuous accounts
    profiles = {}
    for arm in ALL_8_ARMS:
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
                "budget_and_head_constraint_fee_incl": summarize_head_constraint(arr, m),
            }
        profiles[arm] = {
            "by_slice": by_slice,
            "full_lot_breadth": strip_private(lot_summaries[arm]),
        }

    # 6. Primary contrast, exact 3-part daily bridge, and auxiliary contrasts
    contrast_defs = {
        "primary_E3_minus_E2": [(+1, "headfirstE_eq2_c3"), (-1, "headfirstE_eq2_c2")],
        "bridge_B3_minus_B2": [(+1, "base_only_c3"), (-1, "base_only_c2")],
        "bridge_Q_on_3_minus_2": [(+1, "equal_2_c3"), (-1, "base_only_c3"), (-1, "equal_2_c2"), (+1, "base_only_c2")],
        "bridge_E_add_3_minus_2": [(+1, "headfirstE_eq2_c3"), (-1, "equal_2_c3"), (-1, "headfirstE_eq2_c2"), (+1, "equal_2_c2")],
        "aux_F3_minus_F2": [(+1, "headfirstF_p5_c3"), (-1, "headfirstF_p5_c2")],
        "aux_F3_minus_E3": [(+1, "headfirstF_p5_c3"), (-1, "headfirstE_eq2_c3")],
        "aux_F2_minus_E2": [(+1, "headfirstF_p5_c2"), (-1, "headfirstE_eq2_c2")],
        "aux_FE_did_3_minus_2": [(+1, "headfirstF_p5_c3"), (-1, "headfirstE_eq2_c3"), (-1, "headfirstF_p5_c2"), (+1, "headfirstE_eq2_c2")],
        "aux_E2_minus_Q2": [(+1, "headfirstE_eq2_c2"), (-1, "equal_2_c2")],
        "aux_E3_minus_Q3": [(+1, "headfirstE_eq2_c3"), (-1, "equal_2_c3")],
        "aux_Q2_minus_B2": [(+1, "equal_2_c2"), (-1, "base_only_c2")],
        "aux_Q3_minus_B3": [(+1, "equal_2_c3"), (-1, "base_only_c3")],
    }
    contrasts = {
        cname: compute_linear_contrast(accounts, terms, dates, masks)
        for cname, terms in contrast_defs.items()
    }

    # 7. Head budget constraint summary across 2% vs 3% (dev_308 & all slices)
    head_budget_constraint_audit = {}
    for arm in ("equal_2_c2", "headfirstE_eq2_c2", "headfirstF_p5_c2", "equal_2_c3", "headfirstE_eq2_c3", "headfirstF_p5_c3"):
        head_budget_constraint_audit[arm] = {
            sname: profiles[arm]["by_slice"][sname]["budget_and_head_constraint_fee_incl"]
            for sname in masks
        }

    # 8. Strictly anonymous daily CSV (8 accounts + 5 main contrasts + 3 exact bridge terms)
    csv_sha = None
    if out_csv is not None:
        out_csv_path = Path(out_csv)
        fieldnames = [
            "date", "month", "day_idx",
            "in_first_154", "in_second_154", "in_dev_ex20_ex924", "in_eval_248", "in_old_last60",
            "index2000_bp",
            "E2_buffer_lt_head_cap", "E3_buffer_lt_head_cap",
            "E2_head_shortfall_fee_incl", "E3_head_shortfall_fee_incl",
        ]
        for arm in ALL_8_ARMS:
            s = ARM_SHORT[arm]
            fieldnames.extend([
                f"{s}_prev_nav", f"{s}_nav", f"{s}_ex_bp", f"{s}_net_bp",
                f"{s}_t0_direct_bp", f"{s}_t0_carry_bp", f"{s}_base_alpha_bp", f"{s}_cash_drag_bp",
                f"{s}_im_beta_bp", f"{s}_im_basis_bp", f"{s}_future_contracts", f"{s}_opening_cash_ratio",
                f"{s}_buffer_fee_incl", f"{s}_head_cap_fee_incl", f"{s}_budget_fee_incl",
                f"{s}_head_reserved_fee_incl", f"{s}_tail_reserved_fee_incl", f"{s}_remaining_slack_fee_incl",
                f"{s}_entry_buy_ex_fee", f"{s}_buy_spent_fee_incl",
                f"{s}_head_paid_fee_incl", f"{s}_tail_paid_fee_incl",
                f"{s}_head_fills", f"{s}_tail_fills", f"{s}_remaining_names",
                f"{s}_t0_tick1_fee_bp", f"{s}_t0_bp1_fee_bp",
            ])
        csv_contrasts = (
            ("E3_E2", contrast_defs["primary_E3_minus_E2"]),
            ("F3_F2", contrast_defs["aux_F3_minus_F2"]),
            ("F3_E3", contrast_defs["aux_F3_minus_E3"]),
            ("F2_E2", contrast_defs["aux_F2_minus_E2"]),
            ("FE_did", contrast_defs["aux_FE_did_3_minus_2"]),
            ("B3_B2", contrast_defs["bridge_B3_minus_B2"]),
            ("Q_on_3_2", contrast_defs["bridge_Q_on_3_minus_2"]),
            ("E_add_3_2", contrast_defs["bridge_E_add_3_minus_2"]),
        )
        for tag, _ in csv_contrasts:
            fieldnames.extend([f"{tag}_ex0_bp", f"{tag}_ex0_5t_bp", f"{tag}_ex1_0t_bp", f"{tag}_ex1_0bp_bp", f"{tag}_net0_bp"])

        with out_csv_path.open("wt", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for i, d in enumerate(dates):
                e2_hf = accounts["headfirstE_eq2_c2"][i]["hf"]
                e3_hf = accounts["headfirstE_eq2_c3"][i]["hf"]
                row_out = {
                    "date": d, "month": d[:7], "day_idx": i,
                    "in_first_154": int(masks["first_154"][i]) if mode == "full" else 0,
                    "in_second_154": int(masks["second_154"][i]) if mode == "full" else 0,
                    "in_dev_ex20_ex924": int(masks["dev_ex20_ex924"][i]) if mode == "full" else 0,
                    "in_eval_248": int(masks["eval_248"][i]) if mode == "full" else 0,
                    "in_old_last60": int(masks["old_last60"][i]) if mode == "full" else 0,
                    "index2000_bp": accounts["headfirstE_eq2_c3"][i]["index2000"] * 1e4,
                    "E2_buffer_lt_head_cap": int(e2_hf["buffer_lt_head_cap"]),
                    "E3_buffer_lt_head_cap": int(e3_hf["buffer_lt_head_cap"]),
                    "E2_head_shortfall_fee_incl": max(0.0, e2_hf["head_cap_yuan"] - e2_hf["buffer_yuan"]),
                    "E3_head_shortfall_fee_incl": max(0.0, e3_hf["head_cap_yuan"] - e3_hf["buffer_yuan"]),
                }
                for arm in ALL_8_ARMS:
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
                        f"{s}_tail_reserved_fee_incl": hf["final_tail_reserved"],
                        f"{s}_remaining_slack_fee_incl": hf["remaining_slack"],
                        f"{s}_entry_buy_ex_fee": r["entry_buy"], f"{s}_buy_spent_fee_incl": r["buy_spent"],
                        f"{s}_head_paid_fee_incl": r["head_paid_fee_incl"], f"{s}_tail_paid_fee_incl": r["tail_paid_fee_incl"],
                        f"{s}_head_fills": r["head_fills"], f"{s}_tail_fills": r["tail_fills"],
                        f"{s}_remaining_names": r["remaining_names"],
                        f"{s}_t0_tick1_fee_bp": r["t0_tick1_fee_bp"], f"{s}_t0_bp1_fee_bp": r["t0_bp1_fee_bp"],
                    })
                for tag, terms in csv_contrasts:
                    exd = sum(sgn * accounts[arm][i]["ex_bp"] for sgn, arm in terms)
                    t1d = sum(sgn * accounts[arm][i]["t0_tick1_fee_bp"] for sgn, arm in terms)
                    b1d = sum(sgn * accounts[arm][i]["t0_bp1_fee_bp"] for sgn, arm in terms)
                    netd = sum(sgn * accounts[arm][i]["net_bp"] for sgn, arm in terms)
                    row_out[f"{tag}_ex0_bp"] = exd
                    row_out[f"{tag}_ex0_5t_bp"] = exd - 0.5 * t1d
                    row_out[f"{tag}_ex1_0t_bp"] = exd - t1d
                    row_out[f"{tag}_ex1_0bp_bp"] = exd - b1d
                    row_out[f"{tag}_net0_bp"] = netd
                w.writerow(row_out)
        csv_sha = sha(out_csv_path)

    report = {
        "schema": "headcash-v16-report",
        "mode": mode,
        "sessions": n,
        "capital_yuan": CAP,
        "target_cash_tiers_pct": [2, 3],
        "base_only_interpretation_note": (
            "base_only_c2 and base_only_c3 are Active-intraday-T0-off continuous accounts (base holdings + IM hedge + cash), "
            "NOT pure cash; each independent continuous account uses its own daily opening prev_nav."
        ),
        "fee_labeling_convention": {
            "fee_incl_fields": "buffer, head_cap, head_budget, budget, reserved, remaining_slack, head_shortfall, buy_spent, head_paid, tail_paid include buy_fee=0.00009 (含买费 0.9bp)",
            "ex_fee_fields": "entry_buy, exit_sell are pure trade notional excluding exchange fees (不含费成交额)",
        },
        "stress_sensitivity_only": True,
        "no_claim_original_price_omitted_impact": True,
        "no_double_counting_existing_impact_or_fees": True,
        "verification": {
            "d5_independent_audit_headcash_4arms": hc_audit,
            "reused_old_ledger_shas_verified": {
                "prefund_6files": prefund_shas,
                "cashbridge_6files": cashbridge_shas,
                "headfirst_v15_7files": headfirst_shas,
            },
            "cashbridge_vs_prefund_version_parity_6files": cb_vs_prefund_parity,
            "headcash_vs_headfirst_v15_E3_F3_reproduction_7files": hc_vs_v15_parity,
            "pilot_prefix_parity_7files": prefix_parity,
            "exact_daily_bridge_max_abs_err": max_bridge_err,
            "orders_physical_share_and_price_audit": {
                "cashbridge_B2_B3": audit_cb,
                "prefund_Q2_Q3": audit_pf,
                "headcash_E2_F2_E3_F3": audit_hc,
                "total_price_anomalies": total_price_anomalies,
                "total_unattributable_events": total_unattributable,
            },
        },
        "head_budget_constraint_audit": head_budget_constraint_audit,
        "profiles": profiles,
        "contrasts": contrasts,
        "headcash_daily_csv": Path(out_csv).name if out_csv else None,
        "headcash_daily_csv_sha256": csv_sha,
    }
    Path(out_json).write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    if mode == "full":
        e3e2 = contrasts["primary_E3_minus_E2"]["dev_308"]
        b3b2 = contrasts["bridge_B3_minus_B2"]["dev_308"]
        qon = contrasts["bridge_Q_on_3_minus_2"]["dev_308"]
        eadd = contrasts["bridge_E_add_3_minus_2"]["dev_308"]
        f3f2 = contrasts["aux_F3_minus_F2"]["dev_308"]
        f2e2 = contrasts["aux_F2_minus_E2"]["dev_308"]
        f3e3 = contrasts["aux_F3_minus_E3"]["dev_308"]
        print(json.dumps({
            "mode": mode,
            "sessions": n,
            "total_price_anomalies": total_price_anomalies,
            "total_unattributable_events": total_unattributable,
            "max_bridge_err": max_bridge_err,
            "E2_buf_lt_head_cap_days": head_budget_constraint_audit["headfirstE_eq2_c2"]["dev_308"]["buffer_lt_head_cap_days"],
            "E3_buf_lt_head_cap_days": head_budget_constraint_audit["headfirstE_eq2_c3"]["dev_308"]["buffer_lt_head_cap_days"],
            "dev308_E3_E2_ex0_bp": round(e3e2["ex_0tick"]["mean_bp"], 4),
            "dev308_E3_E2_ex1t_bp": round(e3e2["ex_1_0tick"]["mean_bp"], 4),
            "dev308_bridge_B3_B2_ex0_bp": round(b3b2["ex_0tick"]["mean_bp"], 4),
            "dev308_bridge_Qon_3_2_ex0_bp": round(qon["ex_0tick"]["mean_bp"], 4),
            "dev308_bridge_Eadd_3_2_ex0_bp": round(eadd["ex_0tick"]["mean_bp"], 4),
            "dev308_F3_F2_ex0_bp": round(f3f2["ex_0tick"]["mean_bp"], 4),
            "dev308_F2_E2_ex0_bp": round(f2e2["ex_0tick"]["mean_bp"], 4),
            "dev308_F3_E3_ex0_bp": round(f3e3["ex_0tick"]["mean_bp"], 4),
            "csv_sha256": csv_sha,
        }, indent=2))
    else:
        print(json.dumps({
            "mode": mode,
            "sessions": n,
            "pilot_verified": True,
            "total_price_anomalies": total_price_anomalies,
            "max_bridge_err": max_bridge_err,
        }))


if __name__ == "__main__":
    hc_root = Path(sys.argv[1])
    work_ro = Path(sys.argv[2])
    prefund_root = Path(sys.argv[3])
    cashbridge_root = Path(sys.argv[4])
    headfirst_root = Path(sys.argv[5])
    mode = sys.argv[6]
    out_json = Path(sys.argv[7])
    out_csv = Path(sys.argv[8]) if len(sys.argv) > 8 and sys.argv[8] != "-" else None
    pilot_root = Path(sys.argv[9]) if len(sys.argv) > 9 else None
    build_report(hc_root, work_ro, prefund_root, cashbridge_root, headfirst_root, mode, out_json, out_csv, pilot_root)
