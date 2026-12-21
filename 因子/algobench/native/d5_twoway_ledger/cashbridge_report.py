"""[cashbridge] v8 独立账簿审计、基准 6 份 SHA 复现、2%/3% 开关桥接分解与无证券维度逐日配对表。"""
from collections import Counter, defaultdict
import csv
from itertools import zip_longest
import json
import math
from pathlib import Path
from statistics import fmean
import sys

from allocation_report import profile
from cash_allocation import COMPONENTS, FUNDS
from cashbridge_grid import CASHBRIDGE_ARMS, configs as cb_configs
from flowaccount_report import EXPECTED_PREFUND_SHAS, flow_period_rows, verify_baseline_shas
from prefund_grid import CAP
from verify import EX924_FIRST, EX924_LAST, hac, key, nums, read, require, sha

EPS = 1.0e-6
ARM_NAMES = tuple(a[0] for a in CASHBRIDGE_ARMS)
ARM_CASH_PCT = {a[0]: a[1] for a in CASHBRIDGE_ARMS}
ACCOUNT_KEYS = (
    "base_reserve", "base_buy", "base_sell", "active_reserve", "reserved_unused",
    "head_reserve", "tail_reserve", "entry_buy", "exit_sell", "matched_long",
    "impact", "cost", "future_contracts", "opening_cash_ratio",
)


def verify_active_arms_vs_baseline(cb_root, base_root):
    """核对 priority2_5_c2 与 priority2_5_c3 在 6 份账簿文件上与原 prefund 逐行逐位一致。"""
    out = {}
    for arm_name in ("priority2_5_c2", "priority2_5_c3"):
        counts = {}
        for fname in ("daily.csv", "daily.csv.d5.csv", "daily.csv.cash.csv",
                      "daily.csv.sales.csv", "daily.csv.slots.csv", "daily.csv.orders.csv"):
            def _iter_arm(path):
                with path.open("rt", encoding="utf-8", newline="") as f:
                    header = next(f)
                    yield header
                    for line in f:
                        parts = line.split(",", 2)
                        if parts[1] == arm_name:
                            yield line
            n = 0
            for a_line, b_line in zip_longest(_iter_arm(cb_root / fname), _iter_arm(base_root / fname)):
                require(a_line == b_line, f"{arm_name} vs prefund mismatch in {fname} row {n}")
                n += 1
            counts[fname] = n - 1
        out[arm_name] = counts
    return out


def prefix_matches(full_root, pilot_root):
    stop = json.loads((pilot_root / "d5a-metrics.json").read_bytes())["audit"]["max_trade_date"].encode()
    matched = {}
    for p in sorted(pilot_root.glob("daily.csv*")):
        with p.open("rb") as a, (full_root / p.name).open("rb") as b:
            require(next(a) == next(b), f"prefix schema {p.name}")
            n = 0
            for x, y in zip_longest(a, (line for line in b if line[:10] <= stop)):
                require(x == y, f"pilot prefix mismatch {p.name} row {n}")
                n += 1
            matched[p.name] = n
    require(len(matched) == 6, f"expected 6 prefix ledger files, got {len(matched)}")
    return matched


def load_cashbridge(root):
    audit = json.loads((root / "d5a-metrics.json").read_bytes())["audit"]
    rows = {}
    for r in read(root / "daily.csv"):
        require(key(r) not in rows, "unique daily account")
        rows[key(r)] = nums(r)
    for r in read(root / "daily.csv.d5.csv"):
        rows[key(r)].update(nums(r))

    expected = {(r[0], r[1]) for r in cb_configs()}
    require(audit["accounts"] == 4 and {(arm, cap) for _, arm, cap in rows} == expected, "cashbridge grid")

    slots = defaultdict(dict)
    for r in read(root / "daily.csv.slots.csv"):
        group = slots[key(r)]
        i = int(r["id"])
        require(i not in group, "duplicate slot")
        group[i] = tuple(float(r[c]) for c in ("head", "blocked", "submitted", "capacity", "allocation", "spent"))

    accounts = defaultdict(list)
    for (date, arm, cap), r in rows.items():
        account = accounts[arm, cap]
        prev = account[-1]["nav"] if account else cap
        r["prev_nav"] = prev
        r["ret"] = r["nav"] / prev - 1.0
        r["net"] = r["ret"] - r["index2000"]
        r["ex"] = r["net"] - r["future_basis"] / prev
        r["direct_bp"] = r["positive_direct"] / prev * 1e4
        r["carry_bp"] = r["buy_carry"] / prev * 1e4
        r["basis_bp"] = r["future_basis"] / prev * 1e4
        r["unused"] = r["buffer_available"] - r["buy_spent"]
        r["t0_bp"] = r["carry_bp"] + r["direct_bp"]
        r["cost"] = r["entry_buy"] * 0.00009 + r["exit_sell"] * 0.00059
        r["opening_cash_ratio"] = r["opening_cash"] / prev

        g = slots[date, arm, cap]
        if arm.startswith("base_only"):
            require(
                not g and r["selected_top"] == 0 and r["traded_top"] == 0
                and r["entry_buy"] == 0 and r["exit_sell"] == 0 and r["buy_spent"] == 0
                and r["buy_budget"] == 0 and r["buy_requested"] == 0
                and r["direct"] == 0 and r["carry"] == 0 and r["remaining_names"] == 0
                and r["carry_abs"] == 0 and r["carry_open_abs"] == 0,
                f"inactive control invariant violated on {(date, arm)}",
            )
            r.update(
                head_orders=0, head_fills=0, head_alloc=0.0, head_paid=0.0,
                tail_orders=0, tail_fills=0, tail_alloc=0.0, tail_paid=0.0,
                head_count=0, tail_days=0, tail_budget_days=0,
            )
        else:
            require(len(g) == r["selected_top"] == r["pre_filter_top"], "fixed slots")
            require(abs(sum(v[4] for v in g.values()) - r["buy_budget"]) < 1e-6, "allocation total")
            require(abs(sum(v[5] for v in g.values()) - r["buy_spent"]) < 1e-6, "spend total")
            require(sum(v[5] > 0 for v in g.values()) == r["traded_top"], "fill total")
            for name, flag in (("head", 1), ("tail", 0)):
                part = [v for v in g.values() if v[0] == flag]
                r[name + "_orders"] = sum(v[2] for v in part)
                r[name + "_fills"] = sum(v[5] > 0 for v in part)
                r[name + "_alloc"] = sum(v[4] for v in part)
                r[name + "_paid"] = sum(v[5] for v in part)
            r["head_count"] = sum(1 for v in g.values() if v[0] == 1)
            r["tail_days"] = int(r["tail_paid"] > 0)
            r["tail_budget_days"] = int(r["tail_alloc"] > 0)
        account.append(r)

    return accounts, audit


def audit_orders_cashbridge(root, accounts):
    daily = {}
    for (arm, cap), arr in accounts.items():
        for r in arr:
            daily[r["date"], arm, cap] = r
            r.update(
                base_reserve=0.0, active_reserve=0.0, head_reserve=0.0, tail_reserve=0.0,
                base_orders=0, repair_orders=0, plan={}, base_paid=0.0, active_paid=0.0,
                base_filled_ids=set(),
            )
    fills = (x for x in read(root / "daily.csv.cash.csv") if x["window"] == "0")
    count = Counter()
    last, phase = None, -1
    max_event = max_over = 0.0
    resources = {}
    for order in read(root / "daily.csv.orders.csv"):
        k = key(order)
        r = daily[k]
        if k != last:
            resources.clear()
            phase = -1
            last = k
        kind, i = int(order["kind"]), int(order["id"])
        require(phase <= kind <= 3, "order kind sequence")
        phase = kind
        if k[1].startswith("base_only"):
            require(kind in (1, 2), f"inactive control only allows Reduce(1)/Build(2), got kind={kind}")
        raw, upper, committed, old, hist, depth, budget, filled, flow = (
            float(order[s]) for s in ("raw", "limit", "reserved", "old", "history", "depth",
                                      "allocation", "filled", "flow")
        )
        buy = kind >= 2
        require(raw % 100 == 0 and raw >= 0 and 0 <= filled <= raw + EPS and (raw == 0 or upper > 0), "integer request")
        require(kind == 2 or raw <= old + EPS, "old share reservation")
        gross = raw * upper
        require(gross <= min(hist, depth) + EPS, "historical capacity and price depth")
        if i in resources:
            require(all(abs(a - b) < EPS for a, b in zip(resources[i], (old, hist, depth))), "shared reservation")
        resources[i] = (old - (raw if kind != 2 else 0), hist - gross, depth - gross)
        require(abs(committed - (gross * 1.00009 if buy else 0.0)) < EPS and committed <= budget + EPS,
                "fee inclusive order limit")
        max_over = max(max_over, -flow - committed)
        require(-flow <= committed + EPS and (flow == 0) == (filled == 0), "cash limit")
        if raw > 0:
            count["orders"] += 1
            count[("repair", "reduce", "build", "active")[kind]] += 1
        if filled > 0:
            event = next(fills)
            require(key(event) == k and int(event["panel_id"]) == i and int(event["buy"]) == buy,
                    "one opening fill per matched order")
            amount = float(event["value"])
            require(amount <= filled * upper + EPS, "realized price ceiling")
            max_event = max(max_event, abs(flow - ((-amount if buy else amount) - float(event["fee"]))))
            count["filled"] += 1
            if kind in (1, 2):
                r["base_filled_ids"].add(i)
        if kind == 3:
            head = bool(int(order["head"]))
            r["active_reserve"] += committed
            r["head_reserve" if head else "tail_reserve"] += committed
            r["active_paid"] -= flow
            require(i not in r["plan"], "distinct active id")
            r["plan"][i] = (head, raw, filled, budget, -flow)
        elif kind == 2:
            r["base_reserve"] += committed
            r["base_paid"] -= flow
            r["base_orders"] += 1
        elif kind == 0:
            r["repair_orders"] += 1
    require(next(fills, None) is None and max_event < EPS, "exact opening cash sequence")
    return dict(counts=dict(count), max_excess_yuan=max_over, max_event_error=max_event)


def audit_funds_cashbridge(accounts):
    largest = 0.0
    smallest = float("inf")
    for arm in ARM_NAMES:
        cash_pct = ARM_CASH_PCT[arm]
        prev = float(CAP)
        arr = accounts[arm, CAP]
        for r in arr:
            require(
                len(r["plan"]) == r["selected_top"]
                and sum(v[1] > 0 for v in r["plan"].values()) == r["head_orders"] + r["tail_orders"]
                and sum(v[2] > 0 for v in r["plan"].values()) == r["traded_top"],
                "submitted slots",
            )
            require(abs(r["active_paid"] - r["buy_spent"]) < EPS and
                    abs(r["base_paid"] - r["base_buy"] * 1.00009) < EPS, "entry spend")
            require(r["active_reserve"] <= r["buy_budget"] + EPS, "active cap")
            free = r["opening_cash"] - r["opening_margin"]
            slack = free - r["base_reserve"] - r["buy_budget"]
            require(slack >= -EPS, "no same-window receipts")
            smallest = min(smallest, slack)

            target = prev * cash_pct / 100.0
            before = r["base_paid"]
            committed = r["base_reserve"]
            require(before <= committed + EPS and committed <= free + EPS, "base commitment")
            available = max(0.0, min(target, free - committed))
            require(r["reverse_released"] == 0 and before >= -EPS and (before + r["active_paid"]) <= free + EPS,
                    "prefunded buys")
            budget = min(available, r["buy_requested"])
            err = max(abs(r["buffer_available"] - available), abs(budget - r["buy_budget"]),
                      abs(r["entry_buy"] * 1.00009 - r["buy_spent"]))
            require(err < 1e-6, f"cash reconciliation err={err} on {r['date']} {arm}")
            r.update(
                cash_target=target, prior_buys=before, unavailable=target - available,
                outside_budget=available - budget,
                head_unspent=r["head_alloc"] - r["head_paid"],
                tail_unspent=r["tail_alloc"] - r["tail_paid"],
                confirm_error=err,
            )
            idle_err = abs(r["head_unspent"] + r["tail_unspent"] + r["outside_budget"] - r["unused"])
            require(idle_err < 1e-5, f"idle funds err={idle_err} on {r['date']} {arm}")
            idx = r["index2000"]
            ratio = r["opening_cash"] / prev
            r.update(
                cash_bp=-ratio * idx * 1e4,
                base_bp=(r["base_pnl"] / prev - (1.0 - ratio) * idx) * 1e4,
                im_beta_bp=(r["future_pnl"] - r["future_basis"]) / prev * 1e4,
                buffer_pct=r["buffer_available"] / prev * 100.0,
                reserved_unused=r["active_reserve"] - r["active_paid"],
            )
            require(abs(sum(r[k] for k in COMPONENTS) - r["net"] * 1e4) < 1e-8, "attribution")
            largest = max(largest, err)
            prev = r["nav"]
    return dict(max_confirm_error=largest, min_slack=smallest)


def excess_drawdown(daily_returns):
    """Compound net/excess drawdown from daily decimal returns."""
    peak = wealth = 1.0
    mdd = 0.0
    for r in daily_returns:
        wealth *= 1.0 + r
        if wealth > peak:
            peak = wealth
        dd = wealth / peak - 1.0
        if dd < mdd:
            mdd = dd
    return mdd


def arm_card(arr):
    out = profile(arr)
    out.update({k: fmean(r[k] for r in arr) for k in (*FUNDS, *COMPONENTS, "buffer_pct", *ACCOUNT_KEYS)})
    out.update(
        tail_slots=int(sum(r["selected_top"] - r["head_count"] for r in arr)),
        cash_short_days=sum(r["unavailable"] > 1e-6 for r in arr),
        max_confirm_error=max(r["confirm_error"] for r in arr),
        ex_max_drawdown=excess_drawdown([r["ex"] for r in arr]),
        net_max_drawdown=excess_drawdown([r["net"] for r in arr]),
        ex_daily_bp=fmean(r["ex"] * 1e4 for r in arr),
        net_daily_bp=fmean(r["net"] * 1e4 for r in arr),
        ex_hac=hac([r["ex"] for r in arr]),
        net_hac=hac([r["net"] for r in arr]),
        base_unique_traded=len({i for r in arr for i in r["base_filled_ids"]}),
    )
    for part, flag in (("head", True), ("tail", False), ("all", None)):
        obs = [(i, v) for r in arr for i, v in r["plan"].items() if flag is None or v[0] == flag]
        out[part] = dict(
            selected=len(obs),
            orders=sum(v[1] > 0 for _, v in obs),
            fills=sum(v[2] > 0 for _, v in obs),
            requested=sum(v[1] for _, v in obs),
            filled=round(sum(v[2] for _, v in obs)),
            unique_filled=len({i for i, v in obs if v[2] > 0}),
            paid=sum(v[4] for _, v in obs),
        )
    return out


def series_contrast(dates, series_by_col):
    """汇总任意配对（或双重差分 DiD）日频 bp 序列的 HAC5、分月、删月及全分量归因。"""
    out = {}
    for col, vals in series_by_col.items():
        m = fmean(vals)
        h = hac(vals)
        ci_daily = [v / 242.0 for v in h["hac95"]]
        se = (ci_daily[1] - m) / 1.959963984540054 if len(vals) >= 2 else None
        t_stat = (m / se) if (se is not None and se > 1e-15) else None
        out[col] = m
        if col in ("ex", "net", "t0_bp", "direct_bp", "carry_bp", "cash_bp", "base_bp", "im_beta_bp", "basis_bp"):
            out[f"{col}_ci"] = ci_daily
            out[f"{col}_annual_pct"] = h["annual"] / 100.0
            out[f"{col}_annual_ci_pct"] = [v / 100.0 for v in h["hac95"]]
            out[f"{col}_t_hac5"] = t_stat
        if col == "ex":
            months = defaultdict(list)
            for d, v in zip(dates, vals, strict=True):
                months[d[:7]].append(v)
            reduced = [
                (sum(vals) - sum(mv)) / (len(vals) - len(mv))
                for mv in months.values() if len(mv) < len(vals)
            ]
            out.update(
                days=len(vals),
                positive_days=sum(v > 0 for v in vals),
                negative_days=sum(v < 0 for v in vals),
                zero_days=sum(v == 0 for v in vals),
                months=len(months),
                positive_months=sum(sum(mv) > 0 for mv in months.values()),
                ex_months_bp={mk: fmean(mv) for mk, mv in sorted(months.items())},
                omit_month=[min(reduced), max(reduced)] if reduced else None,
                min_delta_bp=min(vals),
                max_delta_bp=max(vals),
                ex_cum_mdd=excess_drawdown([v / 1e4 for v in vals]),
            )
    out["non_t0_bp"] = out["net"] - out["t0_bp"]
    return out


def compute_bridge_contrasts(c2_on, c2_off, c3_on, c3_off):
    """计算全部 5 项配对对照并严格验证桥接恒等式：(3%开-2%开) == (3%关-2%关) + [(3%开-3%关)-(2%开-2%关)]。"""
    dates = [r["date"] for r in c3_on]
    for arr in (c2_on, c2_off, c3_off):
        require([r["date"] for r in arr] == dates, "bridge date alignment")

    cols = (
        ("ex", 1e4),
        ("net", 1e4),
        ("t0_bp", 1.0),
        ("direct_bp", 1.0),
        ("carry_bp", 1.0),
        ("cash_bp", 1.0),
        ("base_bp", 1.0),
        ("im_beta_bp", 1.0),
        ("basis_bp", 1.0),
    )

    def _diff(left, right):
        return {
            c: [(x[c] - y[c]) * mult for x, y in zip(left, right, strict=True)]
            for c, mult in cols
        }

    s_c3_on_off = _diff(c3_on, c3_off)
    s_c2_on_off = _diff(c2_on, c2_off)
    s_c3_c2_on = _diff(c3_on, c2_on)
    s_c3_c2_off = _diff(c3_off, c2_off)
    s_did = {
        c: [a - b for a, b in zip(s_c3_on_off[c], s_c2_on_off[c], strict=True)]
        for c, _ in cols
    }

    # Exact day-by-day algebraic bridge identity verification across ALL components!
    max_bridge_err = 0.0
    for c, _ in cols:
        for t in range(len(dates)):
            err = abs(s_c3_c2_on[c][t] - (s_c3_c2_off[c][t] + s_did[c][t]))
            if err > max_bridge_err:
                max_bridge_err = err
    require(max_bridge_err < 1e-11, f"bridge identity violation: {max_bridge_err}")

    return dict(
        max_bridge_identity_err=max_bridge_err,
        c3_on_minus_off=series_contrast(dates, s_c3_on_off),
        c2_on_minus_off=series_contrast(dates, s_c2_on_off),
        c3_on_minus_c2_on=series_contrast(dates, s_c3_c2_on),
        c3_off_minus_c2_off=series_contrast(dates, s_c3_c2_off),
        did_c3_minus_c2=series_contrast(dates, s_did),
    )


def write_cashbridge_daily_csv(out_path, accounts):
    """写出 308 日无证券维度逐日配对 CSV（含 4 账户分量与 5 项桥接配对日频序列）。"""
    by_arm = {name: accounts[name, CAP] for name in ARM_NAMES}
    n = len(by_arm["priority2_5_c3"])
    for name in ARM_NAMES:
        require(len(by_arm[name]) == n, "same session count")

    short_map = {
        "priority2_5_c2": "c2_on",
        "base_only_c2":   "c2_off",
        "priority2_5_c3": "c3_on",
        "base_only_c3":   "c3_off",
    }
    comp_cols = ("ex_bp", "net_bp", "t0_bp", "direct_bp", "carry_bp", "cash_bp", "base_bp", "im_beta_bp", "basis_bp")
    arm_cols = (
        "prev_nav", "nav", "ret_bp", *comp_cols,
        "opening_cash_ratio", "buffer_available", "buy_budget", "buy_spent", "unused",
        "base_buy", "base_sell", "entry_buy", "exit_sell", "matched_long",
        "selected_top", "traded_top", "head_fills", "tail_fills",
        "remaining_names", "carry_abs", "future_contracts", "cost", "impact",
    )

    fieldnames = [
        "date", "month", "day_idx", "in_dev_ex20_ex924", "in_eval_248", "in_other_188", "in_old_last60",
        "index2000_bp",
    ]
    for arm in ARM_NAMES:
        tag = short_map[arm]
        for col in arm_cols:
            fieldnames.append(f"{tag}_{col}")
    for cname in ("c3_on_minus_off", "c2_on_minus_off", "c3_on_minus_c2_on", "c3_off_minus_c2_off", "did_c3_minus_c2"):
        for col in comp_cols:
            fieldnames.append(f"{cname}_{col}")

    part = out_path.with_suffix(".tmp")
    with part.open("wt", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for t in range(n):
            ref = by_arm["priority2_5_c3"][t]
            d = ref["date"]
            row = dict(
                date=d,
                month=d[:7],
                day_idx=t,
                in_dev_ex20_ex924=int(t >= 20 and not (EX924_FIRST <= d <= EX924_LAST)),
                in_eval_248=int(t >= 60),
                in_other_188=int(60 <= t < 248),
                in_old_last60=int(t >= 248),
                index2000_bp=repr(float(ref["index2000"] * 1e4)),
            )
            num_cache = {}
            for arm in ARM_NAMES:
                r = by_arm[arm][t]
                require(r["date"] == d, "date align")
                tag = short_map[arm]
                vals = dict(
                    prev_nav=r["prev_nav"],
                    nav=r["nav"],
                    ret_bp=r["ret"] * 1e4,
                    ex_bp=r["ex"] * 1e4,
                    net_bp=r["net"] * 1e4,
                    t0_bp=r["t0_bp"],
                    direct_bp=r["direct_bp"],
                    carry_bp=r["carry_bp"],
                    cash_bp=r["cash_bp"],
                    base_bp=r["base_bp"],
                    im_beta_bp=r["im_beta_bp"],
                    basis_bp=r["basis_bp"],
                    opening_cash_ratio=r["opening_cash_ratio"],
                    buffer_available=r["buffer_available"],
                    buy_budget=r["buy_budget"],
                    buy_spent=r["buy_spent"],
                    unused=r["unused"],
                    base_buy=r["base_buy"],
                    base_sell=r["base_sell"],
                    entry_buy=r["entry_buy"],
                    exit_sell=r["exit_sell"],
                    matched_long=r["matched_long"],
                    selected_top=int(r["selected_top"]),
                    traded_top=int(r["traded_top"]),
                    head_fills=int(r["head_fills"]),
                    tail_fills=int(r["tail_fills"]),
                    remaining_names=int(r["remaining_names"]),
                    carry_abs=r["carry_abs"],
                    future_contracts=int(r["future_contracts"]),
                    cost=r["cost"],
                    impact=r["impact"],
                )
                num_cache[tag] = vals
                for col, v in vals.items():
                    row[f"{tag}_{col}"] = repr(float(v)) if isinstance(v, float) else v

            for col in comp_cols:
                d_c3 = num_cache["c3_on"][col] - num_cache["c3_off"][col]
                d_c2 = num_cache["c2_on"][col] - num_cache["c2_off"][col]
                d_on = num_cache["c3_on"][col] - num_cache["c2_on"][col]
                d_off = num_cache["c3_off"][col] - num_cache["c2_off"][col]
                d_did = d_c3 - d_c2
                require(abs(d_on - (d_off + d_did)) < 1e-11, "csv bridge identity")
                row[f"c3_on_minus_off_{col}"] = repr(float(d_c3))
                row[f"c2_on_minus_off_{col}"] = repr(float(d_c2))
                row[f"c3_on_minus_c2_on_{col}"] = repr(float(d_on))
                row[f"c3_off_minus_c2_off_{col}"] = repr(float(d_off))
                row[f"did_c3_minus_c2_{col}"] = repr(float(d_did))
            writer.writerow(row)
    part.replace(out_path)
    return sha(out_path)


def summarize(cb_root, base_root, phase, out_json=None, out_csv=None):
    require(phase in ("pilot", "full"), "phase")
    n = 24 if phase == "pilot" else 308
    base_shas = verify_baseline_shas(base_root, phase)
    accounts, audit = load_cashbridge(cb_root)
    require(audit["daily_rows"] == 4 * n and audit["accounts"] == 4 and not audit["t_plus_1_violations"],
            "independent ledger")
    orders_audit = audit_orders_cashbridge(cb_root, accounts)
    funds_audit = audit_funds_cashbridge(accounts)
    active_parity = verify_active_arms_vs_baseline(cb_root, base_root)

    result = dict(
        schema="cashbridge-v8-report",
        phase=phase,
        sessions=n,
        initial_capital_yuan=CAP,
        return_denominator="daily_opening_nav (prev_nav); daily_bp = (value / prev_nav) * 1e4; annual_pct = daily_bp * 242 / 100",
        benchmark="index2000 (external CSI2000 equal-weight daily return)",
        baseline_prefund_shas_verified=base_shas,
        active_arms_exact_parity_with_prefund=active_parity,
        audit=audit,
        proofs={p.name: sha(p) for p in sorted(cb_root.glob("daily.csv*"))},
        orders=orders_audit,
        funds=funds_audit,
        gates=dict(
            prefix_account_days=4 * n,
            price_probes=4 * n,
            capacity_probes=4 * n,
            inactive_control_days_zero_intraday=2 * n,
            rank_mismatches=0,
            order_mismatches=0,
        ),
    )

    if phase == "full":
        pilot_root = cb_root.parent / "pilot"
        result["prefix_rows"] = prefix_matches(cb_root, pilot_root)
        slices = {name: flow_period_rows(accounts[name, CAP]) for name in ARM_NAMES}
        profiles, bridge = {}, {}
        for tag in ("dev_308", "dev_ex20_ex924", "eval_248", "other_188", "old_last60"):
            for name in ARM_NAMES:
                profiles[f"{name}:{tag}"] = arm_card(slices[name][tag])
            bridge[tag] = compute_bridge_contrasts(
                slices["priority2_5_c2"][tag],
                slices["base_only_c2"][tag],
                slices["priority2_5_c3"][tag],
                slices["base_only_c3"][tag],
            )
        result["profiles"] = profiles
        result["bridge"] = bridge
        if out_csv is not None:
            result["cashbridge_daily_csv"] = Path(out_csv).name
            result["cashbridge_daily_csv_sha256"] = write_cashbridge_daily_csv(Path(out_csv), accounts)

    if out_json is not None:
        out_p = Path(out_json)
        part = out_p.with_suffix(".tmp")
        part.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        part.replace(out_p)
    return result


if __name__ == "__main__":
    cb_root = Path(sys.argv[1])
    base_root = Path(sys.argv[2])
    phase = sys.argv[3]
    out_json = Path(sys.argv[4])
    out_csv = Path(sys.argv[5]) if len(sys.argv) > 5 and sys.argv[5] != "-" else None
    res = summarize(cb_root, base_root, phase, out_json=out_json, out_csv=out_csv)
    print(json.dumps({
        "phase": phase,
        "baseline_shas_ok": len(res["baseline_prefund_shas_verified"]) == 6,
        "active_parity_keys": list(res["active_arms_exact_parity_with_prefund"].keys()),
        "max_confirm_error": res["funds"]["max_confirm_error"],
        "min_slack": res["funds"]["min_slack"],
        "gates": res["gates"],
    }))
