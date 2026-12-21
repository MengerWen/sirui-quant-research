"""[exitcapacity] v12 独立账簿审计、1亿AM原账逐位复现、4规模xAM/PM交互、跨日漂移与同状态反事实、v11同口径1跳压力及匿名逐日表。"""
from collections import Counter, defaultdict
import csv
from itertools import zip_longest
import json
import math
from pathlib import Path
from statistics import fmean
import sys

from exitcapacity_grid import CAPITALS, EXITCAP_ARMS, configs as ec_configs
from flowaccount_report import EXPECTED_PREFUND_SHAS, verify_baseline_shas
from tickstress_report import (
    BUY_FEE,
    SELL_FEE,
    TICK_YUAN as TICK_SIZE,
    read_projection_factors_and_limits,
)
from verify import EX924_FIRST, EX924_LAST, key, nums, read, require, sha


def hac5_stats(vals):
    n = len(vals)
    require(n > 0, "empty hac5 series")
    m = fmean(vals)
    xc = [v - m for v in vals]
    gamma0 = sum(x * x for x in xc) / n
    lrv = gamma0
    max_lag = min(5, n - 1)
    for lag in range(1, max_lag + 1):
        w = 1.0 - lag / (max_lag + 1.0)
        g = sum(xc[i] * xc[i - lag] for i in range(lag, n)) / n
        lrv += 2.0 * w * g
    lrv = max(lrv, 0.0)
    se = math.sqrt(lrv / n)
    z = 1.959963984540054
    return {
        "mean": m,
        "se": se,
        "t_hac5": (m / se) if se > 0.0 else 0.0,
        "hac95": [m - z * se, m + z * se],
    }

EPS = 1.0e-6
CAP_TAG = {
    20_000_000: "20m",
    30_000_000: "30m",
    50_000_000: "50m",
    100_000_000: "100m",
}
ARM_TAG = {
    "equal_2_am_c3": "eq2_am",
    "priority2_5_am_c3": "p5_am",
    "equal_2_pm_c3": "eq2_pm",
    "priority2_5_pm_c3": "p5_pm",
    "base_only_c3": "base",
}
SLICE_NAMES = ("dev_308", "first_154", "second_154", "dev_ex20_ex924", "eval_248", "old_last60")


def slice_masks(dates):
    n = len(dates)
    require(n in (24, 308), f"unexpected session count {n}")
    if n == 24:
        return {"pilot_24": [True] * 24}
    return {
        "dev_308": [True] * n,
        "first_154": [i < 154 for i in range(n)],
        "second_154": [i >= 154 for i in range(n)],
        "dev_ex20_ex924": [i >= 20 and not (EX924_FIRST <= d <= EX924_LAST) for i, d in enumerate(dates)],
        "eval_248": [i >= 60 for i in range(n)],
        "old_last60": [i >= n - 60 for i in range(n)],
    }


def verify_1e8_reference_parity(ec_root, prefund_root, cashbridge_root):
    """核对 1e8 AM 三户（equal_2_am_c3 / priority2_5_am_c3 / base_only_c3）与原 prefund/cashbridge 6 份账簿逐行逐位一致。"""
    checks = [
        ("equal_2_am_c3", "equal_2_c3", prefund_root),
        ("priority2_5_am_c3", "priority2_5_c3", prefund_root),
        ("base_only_c3", "base_only_c3", cashbridge_root),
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
    for ec_arm, ref_arm, ref_root in checks:
        counts = {}
        for fname in files:
            def _iter_norm(path, target_arm, norm_arm, cap_str="100000000"):
                with path.open("rt", encoding="utf-8", newline="") as f:
                    header = next(f)
                    yield header
                    for line in f:
                        parts = line.split(",", 3)
                        if parts[1] == target_arm and parts[2].startswith(cap_str):
                            if target_arm != norm_arm:
                                yield f"{parts[0]},{norm_arm},{parts[2]},{parts[3]}"
                            else:
                                yield line
            n = 0
            for a_line, b_line in zip_longest(
                _iter_norm(ec_root / fname, ec_arm, ref_arm),
                _iter_norm(ref_root / fname, ref_arm, ref_arm),
            ):
                require(a_line == b_line, f"1e8 parity mismatch {ec_arm} vs {ref_arm} in {fname} row {n}")
                n += 1
            counts[fname] = n - 1
        out[f"{ec_arm}=={ref_arm}"] = counts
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
    require(len(matched) == 7, f"expected 7 prefix ledger files (incl. same_state.csv), got {len(matched)}")
    return matched


def max_drawdown_from_returns(rets):
    wealth = 1.0
    peak = 1.0
    mdd = 0.0
    for r in rets:
        wealth *= 1.0 + r
        if wealth > peak:
            peak = wealth
        dd = wealth / peak - 1.0
        if dd < mdd:
            mdd = dd
    return mdd, wealth - 1.0


def load_daily_and_slots(root):
    audit = json.loads((root / "d5a-metrics.json").read_bytes())["audit"]
    rows = {}
    for r in read(root / "daily.csv"):
        k = key(r)
        require(k not in rows, "duplicate daily key")
        rows[k] = nums(r)
    for r in read(root / "daily.csv.d5.csv"):
        rows[key(r)].update(nums(r))

    expected = {(r[0], r[1]) for r in ec_configs()}
    require(audit["accounts"] == 20 and {(arm, cap) for _, arm, cap in rows} == expected, "exitcapacity 20-account grid")

    slots = defaultdict(dict)
    for r in read(root / "daily.csv.slots.csv"):
        g = slots[key(r)]
        i = int(r["id"])
        require(i not in g, "duplicate slot")
        g[i] = tuple(float(r[c]) for c in ("head", "blocked", "submitted", "capacity", "allocation", "spent"))

    accounts = defaultdict(list)
    for (date, arm, cap), r in rows.items():
        acc = accounts[arm, cap]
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
        # Verify exact waterfall identity
        wf = (
            r["base_alpha_bp"]
            + r["direct_bp"]
            + r["carry_bp"]
            + r["cash_drag_bp"]
            + r["im_net_bp"]
            - r["net_bp"]
        )
        require(abs(wf) < 1e-8, f"waterfall error {wf} on {(date, arm, cap)}")
        wf_ex = (
            r["base_alpha_bp"]
            + r["direct_bp"]
            + r["carry_bp"]
            + r["cash_drag_bp"]
            + r["im_beta_bp"]
            - r["ex_bp"]
        )
        require(abs(wf_ex) < 1e-8, f"ex-basis waterfall error {wf_ex} on {(date, arm, cap)}")

        g = slots[date, arm, cap]
        if arm == "base_only_c3":
            require(
                not g and r["selected_top"] == 0 and r["traded_top"] == 0
                and r["entry_buy"] == 0 and r["exit_sell"] == 0 and r["direct"] == 0 and r["carry"] == 0
                and r["remaining_names"] == 0 and r["carry_abs"] == 0,
                f"base_only invariant violated on {(date, cap)}",
            )
            r["slots_map"] = {}
        else:
            require(len(g) == r["selected_top"], "slot count")
            require(abs(sum(v[4] for v in g.values()) - r["buy_budget"]) < 1e-6, "alloc sum")
            require(abs(sum(v[5] for v in g.values()) - r["buy_spent"]) < 1e-6, "spent sum")
            require(sum(v[5] > 0 for v in g.values()) == r["traded_top"], "traded_top sum")
            r["slots_map"] = g
        acc.append(r)

    return accounts, audit


def audit_orders_and_lots_and_ticks(root, accounts, work_ro, dates):
    """单趟流式完成：订单保留审计 + 物理股数/价格区间审计 + 执行日1跳/1bp压力 + 逐笔开仓盈亏归属与正盈利股数。"""
    n_sz = len((work_ro / "codes.txt").read_text(encoding="utf-8").split())
    factors_list, _refs_list, lim_dn_list, lim_up_list, _ret_list = read_projection_factors_and_limits(
        work_ro, dates, n_sz
    )
    proj_by_date = {
        d: (factors_list[idx], lim_up_list[idx], lim_dn_list[idx])
        for idx, d in enumerate(dates)
    }

    # Index daily records
    daily = {}
    for (arm, cap), arr in accounts.items():
        for r in arr:
            daily[r["date"], arm, cap] = r
            r["t0_tick1_fee_yuan"] = 0.0
            r["t0_tick1_px_yuan"] = 0.0
            r["t0_bp1_fee_yuan"] = 0.0
            r["all_tick1_fee_yuan"] = 0.0
            r["all_bp1_fee_yuan"] = 0.0

    # Pass 1: audit orders.csv and capture w=0 event kinds (for exact matching with cash.csv)
    w0_kinds = defaultdict(list)  # (date, arm, cap) -> list of (id, buy, kind, head, filled_raw, flow)
    order_counts = Counter()
    max_over_yuan = 0.0
    last_k = None
    phase = -1
    resources = {}
    for order in read(root / "daily.csv.orders.csv"):
        k = key(order)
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
        require(kind == 2 or raw <= old + EPS, f"old share cap {k}")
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

    # Pass 2: stream cash.csv -> physical shares, price-band audit, execution-day stress, and FIFO lot attribution
    w0_pos = Counter()
    max_w0_raw_err = 0.0
    max_fee_err = 0.0
    max_nonint_err = 0.0
    price_anomalies = 0
    unattributable = 0
    t0_events_total = 0
    base_events_total = 0

    # Per-account FIFO active lots: open_lots[(arm, cap)][panel_id] = list of lot dicts
    open_lots = defaultdict(lambda: defaultdict(list))
    closed_lots = defaultdict(list)

    for ev in read(root / "daily.csv.cash.csv"):
        k = key(ev)
        d, arm, cap = k
        r = daily[k]
        w = int(ev["window"])
        buy = int(ev["buy"])
        pid = int(ev["panel_id"])
        qty = float(ev["qty"])
        val = float(ev["value"])
        fee = float(ev["fee"])
        expected_fee = val * (BUY_FEE if buy else SELL_FEE)
        max_fee_err = max(max_fee_err, abs(fee - expected_fee))
        require(abs(fee - expected_fee) < 1e-7, f"fee mismatch {k}")

        factors, lu_arr, ld_arr = proj_by_date[d]
        fac = factors[pid]
        require(fac > 0.0, f"missing factor {d} {pid}")
        raw_t = qty * fac
        max_nonint_err = max(max_nonint_err, abs(raw_t - round(raw_t)))
        px = val / raw_t
        lu, ld = lu_arr[pid], ld_arr[pid]
        if lu > 0 and ld > 0:
            if px > lu * 1.10 + 1e-6 or px < ld * 0.90 - 1e-6:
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
            oid, obuy, okind, ohead, ofilled, oflow = w0_kinds[k][idx]
            require(oid == pid and obuy == buy, f"w0 order/cash mismatch {k} {idx}")
            max_w0_raw_err = max(max_w0_raw_err, abs(raw_t - ofilled))
            is_t0 = okind in (0, 3)
            head_flag = ohead
        if not is_t0:
            base_events_total += 1
            continue

        t0_events_total += 1
        r["t0_tick1_fee_yuan"] += t1_fee
        r["t0_tick1_px_yuan"] += t1_px
        r["t0_bp1_fee_yuan"] += b1_fee

        acc_key = (arm, cap)
        if buy == 1:
            require(w == 0, f"unexpected buy outside w=0 on {k}")
            open_lots[acc_key][pid].append({
                "open_date": d,
                "pid": pid,
                "head": head_flag,
                "qty_open": qty,
                "qty_rem": qty,
                "entry_yuan": val,
                "entry_flow": -val - fee,
                "exit_flow": 0.0,
                "tick1_fee_yuan": t1_fee,
                "bp1_fee_yuan": b1_fee,
                "carried": False,
                "close_date": None,
            })
        else:
            # Match sell FIFO against open_lots[acc_key][pid]
            rem = qty
            queue = open_lots[acc_key][pid]
            while rem > 1e-10:
                if not queue:
                    unattributable += 1
                    break
                lot = queue[0]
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
                    lot["close_date"] = d
                    closed_lots[acc_key].append(lot)
                    queue.pop(0)

    # Check every w0 order consumed
    for k, lst in w0_kinds.items():
        require(w0_pos[k] == len(lst), f"unconsumed w0 orders {k}")

    # Finalize per-account lot & breadth stats & daily bp stress fields
    lot_summaries = {}
    for (arm, cap), arr in accounts.items():
        for r in arr:
            prev = r["prev_nav"]
            r["t0_tick1_fee_bp"] = r["t0_tick1_fee_yuan"] / prev * 1e4
            r["t0_tick1_px_bp"] = r["t0_tick1_px_yuan"] / prev * 1e4
            r["t0_bp1_fee_bp"] = r["t0_bp1_fee_yuan"] / prev * 1e4
            r["all_tick1_fee_bp"] = r["all_tick1_fee_yuan"] / prev * 1e4
            r["all_bp1_fee_bp"] = r["all_bp1_fee_yuan"] / prev * 1e4

        acc_key = (arm, cap)
        unclosed = [lot for q in open_lots[acc_key].values() for lot in q]
        lots_all = closed_lots[acc_key]
        # Verify exact reconciliation of closed+unclosed lot PnL vs ledger T0 total
        ledger_t0_yuan = sum(r["positive_direct"] + r["buy_carry"] for r in arr)
        lots_pnl_yuan = sum(l["entry_flow"] + l["exit_flow"] for l in lots_all)
        if not unclosed:
            require(abs(lots_pnl_yuan - ledger_t0_yuan) < 1e-4, f"lot PnL mismatch {acc_key}: {lots_pnl_yuan} vs {ledger_t0_yuan}")

        by_stock_0 = defaultdict(float)
        by_stock_t05 = defaultdict(float)
        by_stock_t10 = defaultdict(float)
        by_stock_bp1 = defaultdict(float)
        head_lots = tail_lots = carried_lots = 0
        entry_yuan_sum = tick1_sum = bp1_sum = 0.0
        for l in lots_all:
            p0 = l["entry_flow"] + l["exit_flow"]
            t1 = l["tick1_fee_yuan"]
            b1 = l["bp1_fee_yuan"]
            pid = l["pid"]
            by_stock_0[pid] += p0
            by_stock_t05[pid] += p0 - 0.5 * t1
            by_stock_t10[pid] += p0 - t1
            by_stock_bp1[pid] += p0 - b1
            if l["head"]:
                head_lots += 1
            else:
                tail_lots += 1
            if l["carried"]:
                carried_lots += 1
            entry_yuan_sum += l["entry_yuan"]
            tick1_sum += t1
            bp1_sum += b1

        def _breadth(dmap):
            if not dmap:
                return dict(distinct=0, pos=0, neg=0, pos_rate=0.0, top1=0.0, top10=0.0, ex_top10=0.0, net_pnl_yuan=0.0)
            vals = sorted(dmap.values(), reverse=True)
            tot = sum(vals)
            t10 = sum(vals[:10])
            pos = sum(1 for v in vals if v > 0)
            neg = sum(1 for v in vals if v < 0)
            return dict(
                distinct=len(vals),
                pos=pos,
                neg=neg,
                pos_rate=pos / len(vals),
                top1=vals[0],
                top10=t10,
                ex_top10=tot - t10,
                net_pnl_yuan=tot,
            )

        lot_summaries[acc_key] = {
            "total_lots": len(lots_all),
            "head_lots": head_lots,
            "tail_lots": tail_lots,
            "carried_lots": carried_lots,
            "terminal_unclosed_lots": len(unclosed),
            "entry_yuan": entry_yuan_sum,
            "pnl_0_yuan": lots_pnl_yuan,
            "ledger_t0_yuan": ledger_t0_yuan,
            "unattributable_residual_yuan": ledger_t0_yuan - lots_pnl_yuan if not unclosed else None,
            "tick1_fee_yuan": tick1_sum,
            "bp1_fee_yuan": bp1_sum,
            "breakeven_ticks_per_leg": (lots_pnl_yuan / tick1_sum) if tick1_sum > 0 else None,
            "breakeven_bp_per_leg": (lots_pnl_yuan / bp1_sum) if bp1_sum > 0 else None,
            "stock_breadth_0": _breadth(by_stock_0),
            "stock_breadth_tick0_5": _breadth(by_stock_t05),
            "stock_breadth_tick1_0": _breadth(by_stock_t10),
            "stock_breadth_bp1_0": _breadth(by_stock_bp1),
            "_traded_pids": set(by_stock_0.keys()),
        }

    audit_summary = {
        "order_counts": dict(order_counts),
        "max_over_reserved_yuan": max_over_yuan,
        "t0_events_total": t0_events_total,
        "base_events_total": base_events_total,
        "max_w0_physical_share_err": max_w0_raw_err,
        "max_fee_err_yuan": max_fee_err,
        "max_nonint_physical_share_err": max_nonint_err,
        "price_anomalies": price_anomalies,
        "unattributable_events": unattributable,
    }
    require(price_anomalies == 0 and unattributable == 0 and max_w0_raw_err < 1e-8 and max_fee_err < 1e-7, audit_summary)
    return audit_summary, lot_summaries


def series_stats(vals, dates):
    st = hac5_stats(vals)
    m = st["mean"]
    ci = st["hac95"]
    month_map = defaultdict(list)
    for d, v in zip(dates, vals):
        month_map[d[:7]].append(v)
    reduced = [
        (sum(vals) - sum(mv)) / (len(vals) - len(mv))
        for mv in month_map.values()
        if len(mv) < len(vals)
    ]
    return {
        "days": len(vals),
        "mean_bp": m,
        "hac95_bp": ci,
        "t_hac5": st["t_hac5"],
        "annual_pct": m * 242.0 / 100.0,
        "annual_ci_pct": [ci[0] * 242.0 / 100.0, ci[1] * 242.0 / 100.0],
        "positive_days": sum(1 for v in vals if v > 0.0),
        "negative_days": sum(1 for v in vals if v < 0.0),
        "zero_days": sum(1 for v in vals if v == 0.0),
        "months": len(month_map),
        "positive_months": sum(1 for mv in month_map.values() if sum(mv) > 0.0),
        "omit_month_bp": [min(reduced), max(reduced)] if reduced else None,
        "min_bp": min(vals),
        "max_bp": max(vals),
    }


def contrast_stats(ex0, net0, t1_diff, b1_diff, comp_diffs, dates):
    res = {
        "ex_0tick": series_stats(ex0, dates),
        "net_0tick": series_stats(net0, dates),
        "ex_0_5tick": series_stats([a - 0.5 * c for a, c in zip(ex0, t1_diff)], dates),
        "ex_1_0tick": series_stats([a - c for a, c in zip(ex0, t1_diff)], dates),
        "ex_1_0bp": series_stats([a - c for a, c in zip(ex0, b1_diff)], dates),
        "added_cost_t0_tick1_bp_mean": fmean(t1_diff),
        "added_cost_t0_bp1_bp_mean": fmean(b1_diff),
        "breakeven_ticks_per_leg": (fmean(ex0) / fmean(t1_diff)) if abs(fmean(t1_diff)) > 1e-12 else None,
        "breakeven_bp_per_leg": (fmean(ex0) / fmean(b1_diff)) if abs(fmean(b1_diff)) > 1e-12 else None,
        "components_bp_mean": {k: fmean(v) for k, v in comp_diffs.items()},
    }
    return res


def compute_entry_drift(am_rows, pm_rows, eq_rows_am, eq_rows_pm, p5_rows_am, p5_rows_pm, lot_summaries, cap):
    """量化跨日演进下 AM vs PM 开仓漂移，以及同通道内 priority2_5 相对 equal_2 的头部漂移与扩股覆盖。"""
    def _am_pm_drift(am, pm):
        nav_drifts = [(y["prev_nav"] - x["prev_nav"]) / x["prev_nav"] * 1e4 for x, y in zip(am, pm)]
        cash_drifts = [(y["opening_cash_ratio"] - x["opening_cash_ratio"]) * 1e4 for x, y in zip(am, pm)]
        entry_diffs = [y["entry_buy"] - x["entry_buy"] for x, y in zip(am, pm)]
        carry_open_diffs = [y["carry_open_abs"] - x["carry_open_abs"] for x, y in zip(am, pm)]
        cand_jacc, fill_jacc = [], []
        tot_fill_am = tot_fill_pm = tot_fill_ov = 0
        for x, y in zip(am, pm):
            sa = set(x["slots_map"].keys())
            sp = set(y["slots_map"].keys())
            if sa or sp:
                cand_jacc.append(len(sa & sp) / len(sa | sp))
            fa = {i for i, v in x["slots_map"].items() if v[5] > 0}
            fp = {i for i, v in y["slots_map"].items() if v[5] > 0}
            tot_fill_am += len(fa)
            tot_fill_pm += len(fp)
            tot_fill_ov += len(fa & fp)
            if fa or fp:
                fill_jacc.append(len(fa & fp) / len(fa | fp))
        return {
            "opening_nav_drift_pm_minus_am_bp_mean": fmean(nav_drifts),
            "opening_nav_drift_abs_max_bp": max(abs(v) for v in nav_drifts),
            "opening_cash_ratio_drift_bp_mean": fmean(cash_drifts),
            "carry_open_abs_diff_yuan_mean": fmean(carry_open_diffs),
            "entry_buy_diff_yuan_mean": fmean(entry_diffs),
            "candidate_jaccard_mean": fmean(cand_jacc) if cand_jacc else 0.0,
            "filled_lot_jaccard_mean": fmean(fill_jacc) if fill_jacc else 0.0,
            "total_filled_lots_am": tot_fill_am,
            "total_filled_lots_pm": tot_fill_pm,
            "total_same_day_same_stock_fills": tot_fill_ov,
            "filled_overlap_fraction_of_am": (tot_fill_ov / tot_fill_am) if tot_fill_am else 0.0,
        }

    def _head_drift(p5, eq2, arm_p5, arm_eq2):
        lost_head = new_head = new_tail = head_changed_days = 0
        for x, y in zip(p5, eq2):
            fp = {i for i, v in x["slots_map"].items() if v[5] > 0}
            fe = {i for i, v in y["slots_map"].items() if v[5] > 0}
            h = {i for i, v in x["slots_map"].items() if v[0] == 1}
            require(h == set(y["slots_map"].keys()), "head rank prefix")
            lost_head += len((fe - fp) & h)
            new_head += len((fp - fe) & h)
            new_tail += len(fp - fe - h)
            if any(abs(x["slots_map"][i][5] - y["slots_map"][i][5]) > 1e-4 for i in h):
                head_changed_days += 1
        p5_pids = lot_summaries[arm_p5, cap]["_traded_pids"]
        eq_pids = lot_summaries[arm_eq2, cap]["_traded_pids"]
        return {
            "new_tail_fills": new_tail,
            "new_head_fills": new_head,
            "lost_head_fills": lost_head,
            "head_paid_changed_days": head_changed_days,
            "p5_distinct_stocks": len(p5_pids),
            "eq2_distinct_stocks": len(eq_pids),
            "net_added_distinct_stocks": len(p5_pids) - len(eq_pids),
            "never_filled_by_eq2_stocks": len(p5_pids - eq_pids),
            "only_filled_by_eq2_stocks": len(eq_pids - p5_pids),
        }

    return {
        "p5_pm_vs_am_drift": _am_pm_drift(p5_rows_am, p5_rows_pm),
        "eq2_pm_vs_am_drift": _am_pm_drift(eq_rows_am, eq_rows_pm),
        "am_p5_vs_eq2_head_drift_and_coverage": _head_drift(p5_rows_am, eq_rows_am, "priority2_5_am_c3", "equal_2_am_c3"),
        "pm_p5_vs_eq2_head_drift_and_coverage": _head_drift(p5_rows_pm, eq_rows_pm, "priority2_5_pm_c3", "equal_2_pm_c3"),
    }


def load_same_state_probes(root):
    probes = defaultdict(list)
    for r in read(root / "daily.csv.same_state.csv"):
        k = (r["arm"], int(float(r["capital"])))
        probes[k].append({c: (v if c in ("date", "arm") else float(v)) for c, v in r.items()})
    return probes


def build_report(ec_root, work_ro, prefund_root, cashbridge_root, mode, out_json, out_csv=None, pilot_root=None):
    accounts, audit = load_daily_and_slots(ec_root)
    dates = [r["date"] for r in accounts["equal_2_am_c3", 100_000_000]]
    n = len(dates)
    require((mode == "pilot" and n == 24) or (mode == "full" and n == 308), f"mode/session mismatch {mode} {n}")

    # 1. Parity checks
    prefund_shas = verify_baseline_shas(prefund_root) if mode == "full" else None
    parity_1e8 = verify_1e8_reference_parity(ec_root, prefund_root, cashbridge_root)
    prefix_parity = verify_pilot_prefix(ec_root, pilot_root) if (mode == "full" and pilot_root is not None) else None

    # 2. Full order, physical-share, price-band, tick-stress & lot breadth audit
    order_and_tick_audit, lot_summaries = audit_orders_and_lots_and_ticks(ec_root, accounts, work_ro, dates)

    # 3. Same-state static probes
    probes = load_same_state_probes(ec_root)
    masks = slice_masks(dates)

    # 4. Profiles, contrasts, drift & same-state 3-way decomposition per scale & slice
    profiles_by_scale = {}
    contrasts_by_scale = {}
    drift_by_scale = {}
    same_state_by_scale = {}

    for cap in CAPITALS:
        ctag = CAP_TAG[cap]
        eq_am = accounts["equal_2_am_c3", cap]
        p5_am = accounts["priority2_5_am_c3", cap]
        eq_pm = accounts["equal_2_pm_c3", cap]
        p5_pm = accounts["priority2_5_pm_c3", cap]
        base = accounts["base_only_c3", cap]

        drift_by_scale[ctag] = compute_entry_drift(
            p5_am, p5_pm, eq_am, eq_pm, p5_am, p5_pm, lot_summaries, cap
        )

        # Profiles per arm x slice
        prof_cap = {}
        for arm_name, _, _, _ in EXITCAP_ARMS:
            arr = accounts[arm_name, cap]
            arm_prof = {}
            for sname, m in masks.items():
                sub = [r for r, ok in zip(arr, m) if ok]
                sdates = [r["date"] for r in sub]
                mdd_nav, cum_nav = max_drawdown_from_returns([r["ret"] for r in sub])
                mdd_ex, cum_ex = max_drawdown_from_returns([r["ex"] for r in sub])
                mdd_net, cum_net = max_drawdown_from_returns([r["net"] for r in sub])
                arm_prof[sname] = {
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
                    "entry_buy_yuan_mean": fmean(r["entry_buy"] for r in sub),
                    "selected_top_sum": int(sum(r["selected_top"] for r in sub)),
                    "traded_top_sum": int(sum(r["traded_top"] for r in sub)),
                    "remaining_names_mean": fmean(r["remaining_names"] for r in sub),
                    "carry_abs_yuan_mean": fmean(r["carry_abs"] for r in sub),
                    "t0_tick1_fee_bp_mean": fmean(r["t0_tick1_fee_bp"] for r in sub),
                    "t0_tick1_fee_yuan_sum": sum(r["t0_tick1_fee_yuan"] for r in sub),
                    "t0_bp1_fee_bp_mean": fmean(r["t0_bp1_fee_bp"] for r in sub),
                    "t0_bp1_fee_yuan_sum": sum(r["t0_bp1_fee_yuan"] for r in sub),
                }
            ls = {k: v for k, v in lot_summaries[arm_name, cap].items() if not k.startswith("_")}
            prof_cap[arm_name] = {"by_slice": arm_prof, "full_lot_breadth": ls}
        profiles_by_scale[ctag] = prof_cap

        # Contrasts per slice
        con_cap = {}
        pair_defs = [
            ("did_expansion_pm_minus_am", lambda i: (p5_pm[i], eq_pm[i], p5_am[i], eq_am[i])),
            ("p5_pm_minus_am", lambda i: (p5_pm[i], p5_am[i])),
            ("eq2_pm_minus_am", lambda i: (eq_pm[i], eq_am[i])),
            ("p5_minus_eq2_am", lambda i: (p5_am[i], eq_am[i])),
            ("p5_minus_eq2_pm", lambda i: (p5_pm[i], eq_pm[i])),
            ("p5_am_minus_base", lambda i: (p5_am[i], base[i])),
            ("p5_pm_minus_base", lambda i: (p5_pm[i], base[i])),
            ("eq2_am_minus_base", lambda i: (eq_am[i], base[i])),
            ("eq2_pm_minus_base", lambda i: (eq_pm[i], base[i])),
        ]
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
        for cname, fn in pair_defs:
            con_cap[cname] = {}
            for sname, m in masks.items():
                idxs = [i for i, ok in enumerate(m) if ok]
                sdates = [dates[i] for i in idxs]
                ex0, net0, t1d, b1d = [], [], [], []
                cd = {k: [] for k, _ in comp_cols}
                for i in idxs:
                    tup = fn(i)
                    if len(tup) == 4:
                        a1, b1, a2, b2 = tup
                        diff = lambda col: (a1[col] - b1[col]) - (a2[col] - b2[col])
                    else:
                        a1, b1 = tup
                        diff = lambda col: a1[col] - b1[col]
                    ex0.append(diff("ex_bp"))
                    net0.append(diff("net_bp"))
                    t1d.append(diff("t0_tick1_fee_bp"))
                    b1d.append(diff("t0_bp1_fee_bp"))
                    for ck, col in comp_cols:
                        cd[ck].append(diff(col))
                con_cap[cname][sname] = contrast_stats(ex0, net0, t1d, b1d, cd, sdates)
        contrasts_by_scale[ctag] = con_cap

        # Same-state static counterfactual 3-way decomposition (exact identity verified!)
        pr_p5 = probes["priority2_5_am_c3", cap]
        pr_eq = probes["equal_2_am_c3", cap]
        require(len(pr_p5) == n and len(pr_eq) == n, "same_state probe length")

        def _probe_ex_bp(row, prefix, idx2000):
            prev = row["prev_nav"]
            ret = row[f"{prefix}_nav"] / prev - 1.0
            net = ret - idx2000
            ex = net - row[f"{prefix}_future_basis"] / prev
            return ex * 1e4

        ss_cap = {}
        for sname, m in masks.items():
            idxs = [i for i, ok in enumerate(m) if ok]
            sdates = [dates[i] for i in idxs]
            ss_slice = {}
            for label, cont_am, cont_pm, pr in [
                ("priority2_5", p5_am, p5_pm, pr_p5),
                ("equal_2", eq_am, eq_pm, pr_eq),
            ]:
                cont_diff = []
                pure_exit = []
                score_switch = []
                same_state_pm = []
                cross_day_drift = []
                pure_exit_t1 = []
                cont_t1 = []
                for i in idxs:
                    idx2000 = cont_am[i]["index2000"]
                    am_ex = _probe_ex_bp(pr[i], "am", idx2000)
                    require(abs(am_ex - cont_am[i]["ex_bp"]) < 1e-8, "same_state AM ex_bp parity")
                    p1_ex = _probe_ex_bp(pr[i], "p1", idx2000)
                    p2_ex = _probe_ex_bp(pr[i], "p2", idx2000)
                    cdiff = cont_pm[i]["ex_bp"] - cont_am[i]["ex_bp"]
                    pe = p1_ex - am_ex
                    sw = p2_ex - p1_ex
                    s2 = p2_ex - am_ex
                    dr = cdiff - s2
                    require(abs((pe + sw + dr) - cdiff) < 1e-10, "3-way decomposition identity")
                    cont_diff.append(cdiff)
                    pure_exit.append(pe)
                    score_switch.append(sw)
                    same_state_pm.append(s2)
                    cross_day_drift.append(dr)
                    prev = pr[i]["prev_nav"]
                    pe_t1 = (pr[i]["p1_t0_tick1_fee_yuan"] - pr[i]["am_t0_tick1_fee_yuan"]) / prev * 1e4
                    pure_exit_t1.append(pe - pe_t1)
                    cont_t1.append(cdiff - (cont_pm[i]["t0_tick1_fee_bp"] - cont_am[i]["t0_tick1_fee_bp"]))
                ss_slice[label] = {
                    "continuous_pm_minus_am": series_stats(cont_diff, sdates),
                    "same_entry_pure_pm_exit_minus_am": series_stats(pure_exit, sdates),
                    "same_state_score_switch_p2_minus_p1": series_stats(score_switch, sdates),
                    "same_state_close_pm_minus_am": series_stats(same_state_pm, sdates),
                    "cross_day_evolution_drift": series_stats(cross_day_drift, sdates),
                    "same_entry_pure_pm_exit_1tick": series_stats(pure_exit_t1, sdates),
                    "continuous_pm_minus_am_1tick": series_stats(cont_t1, sdates),
                    "same_state_cand_overlap_ratio_mean": fmean(
                        pr[i]["n_cand_overlap"] / pr[i]["n_cand_am"]
                        for i in idxs if pr[i]["n_cand_am"] > 0
                    ),
                    "same_state_filled_overlap_ratio_mean": fmean(
                        pr[i]["n_filled_overlap"] / pr[i]["n_filled_am"]
                        for i in idxs if pr[i]["n_filled_am"] > 0
                    ),
                }

            # DiD 3-way decomposition: (priority2_5 - equal_2)
            did_cont, did_pe, did_sw, did_s2, did_dr = [], [], [], [], []
            for i in idxs:
                idx2000 = p5_am[i]["index2000"]
                p5_am_ex = _probe_ex_bp(pr_p5[i], "am", idx2000)
                p5_p1_ex = _probe_ex_bp(pr_p5[i], "p1", idx2000)
                p5_p2_ex = _probe_ex_bp(pr_p5[i], "p2", idx2000)
                eq_am_ex = _probe_ex_bp(pr_eq[i], "am", idx2000)
                eq_p1_ex = _probe_ex_bp(pr_eq[i], "p1", idx2000)
                eq_p2_ex = _probe_ex_bp(pr_eq[i], "p2", idx2000)
                c_val = (p5_pm[i]["ex_bp"] - eq_pm[i]["ex_bp"]) - (p5_am[i]["ex_bp"] - eq_am[i]["ex_bp"])
                pe_val = (p5_p1_ex - eq_p1_ex) - (p5_am_ex - eq_am_ex)
                sw_val = (p5_p2_ex - eq_p2_ex) - (p5_p1_ex - eq_p1_ex)
                s2_val = (p5_p2_ex - eq_p2_ex) - (p5_am_ex - eq_am_ex)
                dr_val = c_val - s2_val
                require(abs((pe_val + sw_val + dr_val) - c_val) < 1e-10, "DiD 3-way identity")
                did_cont.append(c_val)
                did_pe.append(pe_val)
                did_sw.append(sw_val)
                did_s2.append(s2_val)
                did_dr.append(dr_val)
            ss_slice["did_expansion_pm_minus_am"] = {
                "continuous_did": series_stats(did_cont, sdates),
                "same_entry_pure_pm_exit_did": series_stats(did_pe, sdates),
                "same_state_score_switch_did": series_stats(did_sw, sdates),
                "same_state_close_pm_did": series_stats(did_s2, sdates),
                "cross_day_evolution_drift_did": series_stats(did_dr, sdates),
            }
            ss_cap[sname] = ss_slice
        same_state_by_scale[ctag] = ss_cap

    # 5. Export strictly anonymous daily CSV (full mode)
    csv_sha = None
    if out_csv is not None:
        out_csv_path = Path(out_csv)
        fieldnames = [
            "date", "month", "day_idx",
            "in_first_154", "in_second_154", "in_dev_ex20_ex924", "in_eval_248", "in_old_last60",
            "index2000_bp",
        ]
        for cap in CAPITALS:
            ct = CAP_TAG[cap]
            for arm_name, _, _, _ in EXITCAP_ARMS:
                at = ARM_TAG[arm_name]
                pref = f"{ct}_{at}"
                fieldnames.extend([
                    f"{pref}_prev_nav", f"{pref}_nav",
                    f"{pref}_ex_bp", f"{pref}_net_bp",
                    f"{pref}_t0_direct_bp", f"{pref}_t0_carry_bp",
                    f"{pref}_base_alpha_bp", f"{pref}_cash_drag_bp",
                    f"{pref}_im_beta_bp", f"{pref}_im_basis_bp",
                    f"{pref}_future_contracts", f"{pref}_entry_buy", f"{pref}_exit_sell",
                    f"{pref}_remaining_names", f"{pref}_t0_tick1_fee_bp", f"{pref}_t0_bp1_fee_bp",
                ])
            for arm_name in ("equal_2_am_c3", "priority2_5_am_c3"):
                at = "eq2" if arm_name.startswith("equal_2") else "p5"
                fieldnames.extend([
                    f"{ct}_{at}_p1_ex_bp", f"{ct}_{at}_p1_t0_tick1_bp",
                    f"{ct}_{at}_p2_ex_bp", f"{ct}_{at}_p2_t0_tick1_bp",
                    f"{ct}_{at}_cand_overlap_ratio",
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
                    "index2000_bp": accounts["equal_2_am_c3", 100_000_000][i]["index2000"] * 1e4,
                }
                for cap in CAPITALS:
                    ct = CAP_TAG[cap]
                    for arm_name, _, _, _ in EXITCAP_ARMS:
                        at = ARM_TAG[arm_name]
                        pref = f"{ct}_{at}"
                        r = accounts[arm_name, cap][i]
                        row_out[f"{pref}_prev_nav"] = r["prev_nav"]
                        row_out[f"{pref}_nav"] = r["nav"]
                        row_out[f"{pref}_ex_bp"] = r["ex_bp"]
                        row_out[f"{pref}_net_bp"] = r["net_bp"]
                        row_out[f"{pref}_t0_direct_bp"] = r["direct_bp"]
                        row_out[f"{pref}_t0_carry_bp"] = r["carry_bp"]
                        row_out[f"{pref}_base_alpha_bp"] = r["base_alpha_bp"]
                        row_out[f"{pref}_cash_drag_bp"] = r["cash_drag_bp"]
                        row_out[f"{pref}_im_beta_bp"] = r["im_beta_bp"]
                        row_out[f"{pref}_im_basis_bp"] = r["im_basis_bp"]
                        row_out[f"{pref}_future_contracts"] = r["future_contracts"]
                        row_out[f"{pref}_entry_buy"] = r["entry_buy"]
                        row_out[f"{pref}_exit_sell"] = r["exit_sell"]
                        row_out[f"{pref}_remaining_names"] = r["remaining_names"]
                        row_out[f"{pref}_t0_tick1_fee_bp"] = r["t0_tick1_fee_bp"]
                        row_out[f"{pref}_t0_bp1_fee_bp"] = r["t0_bp1_fee_bp"]
                    for arm_name in ("equal_2_am_c3", "priority2_5_am_c3"):
                        at = "eq2" if arm_name.startswith("equal_2") else "p5"
                        pr = probes[arm_name, cap][i]
                        prev = pr["prev_nav"]
                        idx2000 = accounts[arm_name, cap][i]["index2000"]
                        p1_ex = (pr["p1_nav"] / prev - 1.0 - idx2000 - pr["p1_future_basis"] / prev) * 1e4
                        p2_ex = (pr["p2_nav"] / prev - 1.0 - idx2000 - pr["p2_future_basis"] / prev) * 1e4
                        row_out[f"{ct}_{at}_p1_ex_bp"] = p1_ex
                        row_out[f"{ct}_{at}_p1_t0_tick1_bp"] = pr["p1_t0_tick1_fee_yuan"] / prev * 1e4
                        row_out[f"{ct}_{at}_p2_ex_bp"] = p2_ex
                        row_out[f"{ct}_{at}_p2_t0_tick1_bp"] = pr["p2_t0_tick1_fee_yuan"] / prev * 1e4
                        row_out[f"{ct}_{at}_cand_overlap_ratio"] = (
                            pr["n_cand_overlap"] / pr["n_cand_am"] if pr["n_cand_am"] > 0 else 0.0
                        )
                w.writerow(row_out)
        csv_sha = sha(out_csv_path)

    report = {
        "schema": "exitcapacity-v12-report",
        "mode": mode,
        "sessions": n,
        "target_cash_pct": 3,
        "capitals_yuan": list(CAPITALS),
        "stress_sensitivity_only": True,
        "no_claim_original_price_omitted_impact": True,
        "no_double_counting_existing_impact_or_fees": True,
        "same_state_probe_caveat": (
            "Single-day same-state static probes (p1=same AM entry + PM exit, p2=same AM overnight state + close score + PM exit) "
            "mark any day-t unclosed carry to day-t close whereas continuous multi-day paths realize T+k carry; "
            "they isolate same-day exit/score effects from cross-day path evolution and are not a standalone multi-day tradable ledger."
        ),
        "verification": {
            "d5_independent_audit": audit,
            "prefund_full_shas_verified": prefund_shas,
            "parity_1e8_am_vs_prefund_and_cashbridge": parity_1e8,
            "pilot_prefix_parity": prefix_parity,
            "orders_physical_share_and_price_audit": order_and_tick_audit,
        },
        "profiles_by_scale": profiles_by_scale,
        "contrasts_by_scale": contrasts_by_scale,
        "opening_entry_drift_by_scale": drift_by_scale,
        "same_state_3way_decomposition_by_scale": same_state_by_scale,
        "exitcapacity_daily_csv": Path(out_csv).name if out_csv else None,
        "exitcapacity_daily_csv_sha256": csv_sha,
    }
    Path(out_json).write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    # Compact stdout summary
    if mode == "full":
        c100 = contrasts_by_scale["100m"]
        ss100 = same_state_by_scale["100m"]["dev_308"]
        print(json.dumps({
            "mode": mode,
            "sessions": n,
            "price_anomalies": order_and_tick_audit["price_anomalies"],
            "unattributable_events": order_and_tick_audit["unattributable_events"],
            "100m_dev308_did_ex0_bp": round(c100["did_expansion_pm_minus_am"]["dev_308"]["ex_0tick"]["mean_bp"], 4),
            "100m_dev308_did_ex1t_bp": round(c100["did_expansion_pm_minus_am"]["dev_308"]["ex_1_0tick"]["mean_bp"], 4),
            "100m_dev308_p5_pm_minus_am_bp": round(c100["p5_pm_minus_am"]["dev_308"]["ex_0tick"]["mean_bp"], 4),
            "100m_dev308_eq2_pm_minus_am_bp": round(c100["eq2_pm_minus_am"]["dev_308"]["ex_0tick"]["mean_bp"], 4),
            "100m_dev308_p5_3way": {
                "cont": round(ss100["priority2_5"]["continuous_pm_minus_am"]["mean_bp"], 4),
                "pure_exit": round(ss100["priority2_5"]["same_entry_pure_pm_exit_minus_am"]["mean_bp"], 4),
                "score_switch": round(ss100["priority2_5"]["same_state_score_switch_p2_minus_p1"]["mean_bp"], 4),
                "cross_day_drift": round(ss100["priority2_5"]["cross_day_evolution_drift"]["mean_bp"], 4),
            },
            "csv_sha256": csv_sha,
        }, indent=2))
    else:
        print(json.dumps({"mode": mode, "sessions": n, "pilot_verified": True, "price_anomalies": order_and_tick_audit["price_anomalies"]}))


if __name__ == "__main__":
    ec_root = Path(sys.argv[1])
    work_ro = Path(sys.argv[2])
    prefund_root = Path(sys.argv[3])
    cashbridge_root = Path(sys.argv[4])
    mode = sys.argv[5]
    out_json = Path(sys.argv[6])
    out_csv = Path(sys.argv[7]) if len(sys.argv) > 7 and sys.argv[7] != "-" else None
    pilot_root = Path(sys.argv[8]) if len(sys.argv) > 8 else None
    build_report(ec_root, work_ro, prefund_root, cashbridge_root, mode, out_json, out_csv, pilot_root)
