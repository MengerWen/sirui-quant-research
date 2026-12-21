"""[cashfive] v13 独立账簿审计、3%四户逐位复现、5%减3%主检与三段开关/扩股恒等拆解、头部稀释、v11压力及匿名逐日表。"""
from collections import Counter, defaultdict
import csv
from itertools import zip_longest
import json
from pathlib import Path
from statistics import fmean
import sys

from cashfive_grid import CAP, CASHFIVE_ARMS, configs as cf_configs
from exitcapacity_report import (
    contrast_stats,
    hac5_stats,
    max_drawdown_from_returns,
    series_stats,
    slice_masks,
)
from flowaccount_report import verify_baseline_shas
from tickstress_report import (
    BUY_FEE,
    SELL_FEE,
    TICK_YUAN as TICK_SIZE,
    read_projection_factors_and_limits,
)
from verify import key, nums, read, require, sha

EPS = 1.0e-6
ARM_NAMES = tuple(a[0] for a in CASHFIVE_ARMS)
ARM_SHORT = {
    "base_only_c3": "base_c3",
    "equal_2_c3": "eq2_c3",
    "equal_5_c3": "eq5_c3",
    "priority2_5_c3": "p5_c3",
    "base_only_c5": "base_c5",
    "equal_2_c5": "eq2_c5",
    "equal_5_c5": "eq5_c5",
    "priority2_5_c5": "p5_c5",
}


def verify_3pct_reference_parity(cf_root, prefund_root, cashbridge_root):
    """核对 3% 全部四户（base_only_c3 / equal_2_c3 / equal_5_c3 / priority2_5_c3）在 6 份账簿上与原件逐行逐位一致。"""
    checks = [
        ("base_only_c3", cashbridge_root),
        ("equal_2_c3", prefund_root),
        ("equal_5_c3", prefund_root),
        ("priority2_5_c3", prefund_root),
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
            for a_line, b_line in zip_longest(_iter_arm(cf_root / fname), _iter_arm(ref_root / fname)):
                require(a_line == b_line, f"3% parity mismatch {arm_name} in {fname} row {n}")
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
    require(len(matched) == 6, f"expected 6 prefix ledger files, got {len(matched)}")
    return matched


def load_daily_and_slots(root):
    audit = json.loads((root / "d5a-metrics.json").read_bytes())["audit"]
    rows = {}
    for r in read(root / "daily.csv"):
        k = key(r)
        require(k not in rows, "duplicate daily key")
        rows[k] = nums(r)
    for r in read(root / "daily.csv.d5.csv"):
        rows[key(r)].update(nums(r))

    expected = {(r[0], r[1]) for r in cf_configs()}
    require(audit["accounts"] == 8 and {(arm, cap) for _, arm, cap in rows} == expected, "cashfive 8-account grid")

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
            r.update(head_orders=0, head_fills=0, head_alloc=0.0, head_paid=0.0,
                     tail_orders=0, tail_fills=0, tail_alloc=0.0, tail_paid=0.0)
        else:
            require(len(g) == r["selected_top"], "slot count")
            require(abs(sum(v[4] for v in g.values()) - r["buy_budget"]) < 1e-6, "alloc sum")
            require(abs(sum(v[5] for v in g.values()) - r["buy_spent"]) < 1e-6, "spent sum")
            require(sum(v[5] > 0 for v in g.values()) == r["traded_top"], "traded_top sum")
            r["slots_map"] = g
            for tag, flag in (("head", 1), ("tail", 0)):
                part = [v for v in g.values() if v[0] == flag]
                r[f"{tag}_orders"] = sum(1 for v in part if v[2] > 0)
                r[f"{tag}_fills"] = sum(1 for v in part if v[5] > 0)
                r[f"{tag}_alloc"] = sum(v[4] for v in part)
                r[f"{tag}_paid"] = sum(v[5] for v in part)
        acc.append(r)

    return accounts, audit


def audit_orders_lots_ticks(root, accounts, work_ro, dates):
    n_sz = len((work_ro / "codes.txt").read_text(encoding="utf-8").split())
    factors_list, _refs, lim_dn_list, lim_up_list, _rets = read_projection_factors_and_limits(work_ro, dates, n_sz)
    proj_by_date = {d: (factors_list[i], lim_up_list[i], lim_dn_list[i]) for i, d in enumerate(dates)}

    daily = {}
    for arm, arr in accounts.items():
        for r in arr:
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
        k = (order["date"], order["arm"])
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
        d, arm = ev["date"], ev["arm"]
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
    for arm, arr in accounts.items():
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
            "unattributable_residual_yuan": (ledger_t0_yuan - lots_pnl_yuan) if not unclosed else None,
        }

    audit_summary = {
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
    require(price_anomalies == 0 and unattributable == 0 and max_w0_raw_err < 1e-8 and max_fee_err < 1e-7, audit_summary)
    return audit_summary, lot_summaries


def head_drift_and_dilution(accounts, lot_summaries, tier):
    p5 = accounts[f"priority2_5_c{tier}"]
    eq2 = accounts[f"equal_2_c{tier}"]
    eq5 = accounts[f"equal_5_c{tier}"]

    def _cmp_head(left, right):
        lost = added = changed_days = 0
        abs_paid_delta = 0.0
        for x, y in zip(left, right):
            fl = {i for i, v in x["slots_map"].items() if v[5] > 0}
            fr = {i for i, v in y["slots_map"].items() if v[5] > 0}
            h = {i for i, v in x["slots_map"].items() if v[0] == 1}
            require(h == set(y["slots_map"].keys()), "head rank prefix")
            lost += len((fr - fl) & h)
            added += len((fl - fr) & h)
            d_day = sum(abs(x["slots_map"][i][5] - y["slots_map"][i][5]) for i in h)
            abs_paid_delta += d_day
            if d_day > 1e-4:
                changed_days += 1
        return {
            "lost_head_fills": lost,
            "added_head_fills": added,
            "head_paid_changed_days": changed_days,
            "head_abs_paid_delta_yuan_sum": abs_paid_delta,
        }

    p5_pids = lot_summaries[f"priority2_5_c{tier}"]["all"]["_pids"]
    eq2_pids = lot_summaries[f"equal_2_c{tier}"]["all"]["_pids"]
    eq5_pids = lot_summaries[f"equal_5_c{tier}"]["all"]["_pids"]

    return {
        "priority2_5_vs_equal_2_head_drift": {
            **_cmp_head(p5, eq2),
            "p5_head_pnl_0_yuan": lot_summaries[f"priority2_5_c{tier}"]["head"]["pnl_0_yuan"],
            "eq2_head_pnl_0_yuan": lot_summaries[f"equal_2_c{tier}"]["head"]["pnl_0_yuan"],
            "head_drift_pnl_0_yuan": lot_summaries[f"priority2_5_c{tier}"]["head"]["pnl_0_yuan"] - lot_summaries[f"equal_2_c{tier}"]["head"]["pnl_0_yuan"],
            "p5_distinct_stocks": len(p5_pids),
            "eq2_distinct_stocks": len(eq2_pids),
            "net_added_distinct_stocks": len(p5_pids) - len(eq2_pids),
            "never_filled_by_eq2_stocks": len(p5_pids - eq2_pids),
            "only_filled_by_eq2_stocks": len(eq2_pids - p5_pids),
        },
        "equal_5_vs_equal_2_head_dilution": {
            **_cmp_head(eq5, eq2),
            "eq5_head_paid_yuan_sum": sum(r["head_paid"] for r in eq5),
            "eq2_head_paid_yuan_sum": sum(r["head_paid"] for r in eq2),
            "p5_head_paid_yuan_sum": sum(r["head_paid"] for r in p5),
            "eq5_head_pnl_0_yuan": lot_summaries[f"equal_5_c{tier}"]["head"]["pnl_0_yuan"],
            "eq5_tail_pnl_0_yuan": lot_summaries[f"equal_5_c{tier}"]["tail"]["pnl_0_yuan"],
            "eq5_distinct_stocks": len(eq5_pids),
        },
    }


def strip_private(d):
    if isinstance(d, dict):
        return {k: strip_private(v) for k, v in d.items() if not k.startswith("_")}
    return d


def build_report(cf_root, work_ro, prefund_root, cashbridge_root, mode, out_json, out_csv=None, pilot_root=None):
    accounts, audit = load_daily_and_slots(cf_root)
    dates = [r["date"] for r in accounts["priority2_5_c3"]]
    n = len(dates)
    require((mode == "pilot" and n == 24) or (mode == "full" and n == 308), f"mode/sessions {mode} {n}")

    prefund_shas = verify_baseline_shas(prefund_root, mode)
    parity_3pct = verify_3pct_reference_parity(cf_root, prefund_root, cashbridge_root)
    prefix_parity = verify_pilot_prefix(cf_root, pilot_root) if (mode == "full" and pilot_root is not None) else None
    order_tick_audit, lot_summaries = audit_orders_lots_ticks(cf_root, accounts, work_ro, dates)
    masks = slice_masks(dates)

    # Per-arm profiles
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
                "opening_cash_yuan_mean": fmean(r["opening_cash"] for r in sub),
                "opening_cash_ratio_mean": fmean(r["opening_cash_ratio"] for r in sub),
                "entry_buy_yuan_sum": sum(r["entry_buy"] for r in sub),
                "exit_sell_yuan_sum": sum(r["exit_sell"] for r in sub),
                "matched_long_yuan_sum": sum(r["matched_long"] for r in sub),
                "cost_yuan_sum": sum(r["cost_yuan"] for r in sub),
                "base_fee_yuan_sum": sum(r["base_fee"] for r in sub),
                "future_fee_yuan_sum": sum(r["future_fee"] for r in sub),
                "future_roll_yuan_sum": sum(r["future_roll"] for r in sub),
                "impact_yuan_sum": sum(r["impact"] for r in sub),
                "head_orders_sum": int(sum(r["head_orders"] for r in sub)),
                "head_fills_sum": int(sum(r["head_fills"] for r in sub)),
                "tail_orders_sum": int(sum(r["tail_orders"] for r in sub)),
                "tail_fills_sum": int(sum(r["tail_fills"] for r in sub)),
                "head_paid_yuan_sum": sum(r["head_paid"] for r in sub),
                "tail_paid_yuan_sum": sum(r["tail_paid"] for r in sub),
                "selected_top_sum": int(sum(r["selected_top"] for r in sub)),
                "traded_top_sum": int(sum(r["traded_top"] for r in sub)),
                "remaining_names_mean": fmean(r["remaining_names"] for r in sub),
                "carry_abs_yuan_mean": fmean(r["carry_abs"] for r in sub),
                "t0_tick1_fee_bp_mean": fmean(r["t0_tick1_fee_bp"] for r in sub),
                "t0_tick1_fee_yuan_sum": sum(r["t0_tick1_fee_yuan"] for r in sub),
                "t0_bp1_fee_bp_mean": fmean(r["t0_bp1_fee_bp"] for r in sub),
                "t0_bp1_fee_yuan_sum": sum(r["t0_bp1_fee_yuan"] for r in sub),
            }
        profiles[arm] = {
            "by_slice": by_slice,
            "full_lot_breadth": strip_private(lot_summaries[arm]),
        }

    # Contrasts + exact 3-part identity decomposition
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
        ("opening_cash_ratio_bp", "opening_cash_ratio"),
    )

    def _eval_expr(expr_fn, sname, m):
        idxs = [i for i, ok in enumerate(m) if ok]
        sdates = [dates[i] for i in idxs]
        ex0, net0, t1d, b1d = [], [], [], []
        cd = {k: [] for k, _ in comp_cols}
        for i in idxs:
            ex0.append(expr_fn(i, "ex_bp"))
            net0.append(expr_fn(i, "net_bp"))
            t1d.append(expr_fn(i, "t0_tick1_fee_bp"))
            b1d.append(expr_fn(i, "t0_bp1_fee_bp"))
            for ck, col in comp_cols:
                scale = 1e4 if ck == "opening_cash_ratio_bp" else 1.0
                cd[ck].append(expr_fn(i, col) * scale)
        return contrast_stats(ex0, net0, t1d, b1d, cd, sdates)

    def _pair(a, b):
        return lambda i, col: accounts[a][i][col] - accounts[b][i][col]

    def _did(a1, b1, a2, b2):
        return lambda i, col: (accounts[a1][i][col] - accounts[b1][i][col]) - (accounts[a2][i][col] - accounts[b2][i][col])

    contrast_defs = {
        # Sole Primary Test
        "primary_p5_c5_minus_p5_c3": _pair("priority2_5_c5", "priority2_5_c3"),
        # 3-Part Exact Additive Decomposition of Primary Test:
        "part1_base_c5_minus_base_c3": _pair("base_only_c5", "base_only_c3"),
        "part2_head_onoff_did_c5_minus_c3": _did("equal_2_c5", "base_only_c5", "equal_2_c3", "base_only_c3"),
        "part3_tail_expansion_did_c5_minus_c3": _did("priority2_5_c5", "equal_2_c5", "priority2_5_c3", "equal_2_c3"),
        # Auxiliary: Total intraday ON-OFF DiD (part2 + part3)
        "aux_p5_onoff_did_c5_minus_c3": _did("priority2_5_c5", "base_only_c5", "priority2_5_c3", "base_only_c3"),
        # Auxiliary: Head dilution (priority2_5 - equal_5) & equal_5 - equal_2
        "aux_p5_minus_eq5_c5": _pair("priority2_5_c5", "equal_5_c5"),
        "aux_p5_minus_eq5_c3": _pair("priority2_5_c3", "equal_5_c3"),
        "aux_eq5_minus_eq2_c5": _pair("equal_5_c5", "equal_2_c5"),
        "aux_eq5_minus_eq2_c3": _pair("equal_5_c3", "equal_2_c3"),
        # Auxiliary: Within-tier expansion & ON-OFF
        "aux_p5_minus_eq2_c5": _pair("priority2_5_c5", "equal_2_c5"),
        "aux_p5_minus_eq2_c3": _pair("priority2_5_c3", "equal_2_c3"),
        "aux_p5_minus_base_c5": _pair("priority2_5_c5", "base_only_c5"),
        "aux_p5_minus_base_c3": _pair("priority2_5_c3", "base_only_c3"),
        "aux_eq2_minus_base_c5": _pair("equal_2_c5", "base_only_c5"),
        "aux_eq2_minus_base_c3": _pair("equal_2_c3", "base_only_c3"),
        "aux_eq5_minus_base_c5": _pair("equal_5_c5", "base_only_c5"),
        "aux_eq5_minus_base_c3": _pair("equal_5_c3", "base_only_c3"),
        # Cross-tier same arm
        "aux_eq2_c5_minus_eq2_c3": _pair("equal_2_c5", "equal_2_c3"),
        "aux_eq5_c5_minus_eq5_c3": _pair("equal_5_c5", "equal_5_c3"),
    }

    contrasts = {}
    for cname, fn in contrast_defs.items():
        contrasts[cname] = {sname: _eval_expr(fn, sname, m) for sname, m in masks.items()}

    # Assert exact 3-part identity on EVERY day and EVERY slice (0t, 0.5t, 1.0t, 1bp, ex & net)
    max_identity_err = 0.0
    for i in range(n):
        for col in ("ex_bp", "net_bp", "t0_tick1_fee_bp", "t0_bp1_fee_bp"):
            lhs = accounts["priority2_5_c5"][i][col] - accounts["priority2_5_c3"][i][col]
            p1 = accounts["base_only_c5"][i][col] - accounts["base_only_c3"][i][col]
            p2 = (accounts["equal_2_c5"][i][col] - accounts["base_only_c5"][i][col]) - (accounts["equal_2_c3"][i][col] - accounts["base_only_c3"][i][col])
            p3 = (accounts["priority2_5_c5"][i][col] - accounts["equal_2_c5"][i][col]) - (accounts["priority2_5_c3"][i][col] - accounts["equal_2_c3"][i][col])
            max_identity_err = max(max_identity_err, abs(lhs - (p1 + p2 + p3)))
    require(max_identity_err < 1e-12, f"3-part identity err {max_identity_err}")

    drift_and_dilution = {
        "tier_3pct": head_drift_and_dilution(accounts, lot_summaries, 3),
        "tier_5pct": head_drift_and_dilution(accounts, lot_summaries, 5),
    }

    # Anonymous daily CSV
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
                f"{s}_prev_nav", f"{s}_nav",
                f"{s}_ex_bp", f"{s}_net_bp",
                f"{s}_t0_direct_bp", f"{s}_t0_carry_bp",
                f"{s}_base_alpha_bp", f"{s}_cash_drag_bp",
                f"{s}_im_beta_bp", f"{s}_im_basis_bp",
                f"{s}_future_contracts", f"{s}_opening_cash", f"{s}_opening_cash_ratio",
                f"{s}_entry_buy", f"{s}_exit_sell",
                f"{s}_cost_yuan", f"{s}_base_fee_yuan", f"{s}_future_fee_yuan", f"{s}_impact_yuan",
                f"{s}_head_orders", f"{s}_head_fills", f"{s}_tail_orders", f"{s}_tail_fills",
                f"{s}_remaining_names", f"{s}_t0_tick1_fee_bp", f"{s}_t0_bp1_fee_bp",
            ])
        with out_csv_path.open("wt", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for i, d in enumerate(dates):
                row_out = {
                    "date": d,
                    "month": d[:7],
                    "day_idx": i,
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
                    row_out[f"{s}_prev_nav"] = r["prev_nav"]
                    row_out[f"{s}_nav"] = r["nav"]
                    row_out[f"{s}_ex_bp"] = r["ex_bp"]
                    row_out[f"{s}_net_bp"] = r["net_bp"]
                    row_out[f"{s}_t0_direct_bp"] = r["direct_bp"]
                    row_out[f"{s}_t0_carry_bp"] = r["carry_bp"]
                    row_out[f"{s}_base_alpha_bp"] = r["base_alpha_bp"]
                    row_out[f"{s}_cash_drag_bp"] = r["cash_drag_bp"]
                    row_out[f"{s}_im_beta_bp"] = r["im_beta_bp"]
                    row_out[f"{s}_im_basis_bp"] = r["im_basis_bp"]
                    row_out[f"{s}_future_contracts"] = r["future_contracts"]
                    row_out[f"{s}_opening_cash"] = r["opening_cash"]
                    row_out[f"{s}_opening_cash_ratio"] = r["opening_cash_ratio"]
                    row_out[f"{s}_entry_buy"] = r["entry_buy"]
                    row_out[f"{s}_exit_sell"] = r["exit_sell"]
                    row_out[f"{s}_cost_yuan"] = r["cost_yuan"]
                    row_out[f"{s}_base_fee_yuan"] = r["base_fee"]
                    row_out[f"{s}_future_fee_yuan"] = r["future_fee"]
                    row_out[f"{s}_impact_yuan"] = r["impact"]
                    row_out[f"{s}_head_orders"] = r["head_orders"]
                    row_out[f"{s}_head_fills"] = r["head_fills"]
                    row_out[f"{s}_tail_orders"] = r["tail_orders"]
                    row_out[f"{s}_tail_fills"] = r["tail_fills"]
                    row_out[f"{s}_remaining_names"] = r["remaining_names"]
                    row_out[f"{s}_t0_tick1_fee_bp"] = r["t0_tick1_fee_bp"]
                    row_out[f"{s}_t0_bp1_fee_bp"] = r["t0_bp1_fee_bp"]
                w.writerow(row_out)
        csv_sha = sha(out_csv_path)

    report = {
        "schema": "cashfive-v13-report",
        "mode": mode,
        "sessions": n,
        "capital_yuan": CAP,
        "cash_tiers_pct": [3, 5],
        "stress_sensitivity_only": True,
        "no_claim_original_price_omitted_impact": True,
        "no_double_counting_existing_impact_or_fees": True,
        "verification": {
            "d5_independent_audit": audit,
            "prefund_shas_verified": prefund_shas,
            "parity_3pct_4arms_vs_prefund_and_cashbridge": parity_3pct,
            "pilot_prefix_parity": prefix_parity,
            "orders_physical_share_and_price_audit": order_tick_audit,
            "max_3part_identity_err": max_identity_err,
        },
        "profiles": profiles,
        "contrasts": contrasts,
        "head_drift_and_dilution": drift_and_dilution,
        "cashfive_daily_csv": Path(out_csv).name if out_csv else None,
        "cashfive_daily_csv_sha256": csv_sha,
    }
    Path(out_json).write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    if mode == "full":
        c = contrasts
        print(json.dumps({
            "mode": mode,
            "sessions": n,
            "price_anomalies": order_tick_audit["price_anomalies"],
            "unattributable_events": order_tick_audit["unattributable_events"],
            "max_3part_identity_err": max_identity_err,
            "dev308_primary_p5_c5_minus_c3_ex0_bp": round(c["primary_p5_c5_minus_p5_c3"]["dev_308"]["ex_0tick"]["mean_bp"], 4),
            "dev308_part1_base_tier_bp": round(c["part1_base_c5_minus_base_c3"]["dev_308"]["ex_0tick"]["mean_bp"], 4),
            "dev308_part2_head_onoff_did_bp": round(c["part2_head_onoff_did_c5_minus_c3"]["dev_308"]["ex_0tick"]["mean_bp"], 4),
            "dev308_part3_tail_exp_did_bp": round(c["part3_tail_expansion_did_c5_minus_c3"]["dev_308"]["ex_0tick"]["mean_bp"], 4),
            "dev308_primary_1tick_bp": round(c["primary_p5_c5_minus_p5_c3"]["dev_308"]["ex_1_0tick"]["mean_bp"], 4),
            "csv_sha256": csv_sha,
        }, indent=2))
    else:
        print(json.dumps({"mode": mode, "sessions": n, "pilot_verified": True, "price_anomalies": order_tick_audit["price_anomalies"]}))


if __name__ == "__main__":
    cf_root = Path(sys.argv[1])
    work_ro = Path(sys.argv[2])
    prefund_root = Path(sys.argv[3])
    cashbridge_root = Path(sys.argv[4])
    mode = sys.argv[5]
    out_json = Path(sys.argv[6])
    out_csv = Path(sys.argv[7]) if len(sys.argv) > 7 and sys.argv[7] != "-" else None
    pilot_root = Path(sys.argv[8]) if len(sys.argv) > 8 else None
    build_report(cf_root, work_ro, prefund_root, cashbridge_root, mode, out_json, out_csv, pilot_root)
