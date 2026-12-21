"""[flowaccount] v7 独立账簿审计、基准 6 份 SHA 复现核验、分母对账与无证券维度逐日配对汇总。"""
from collections import Counter, defaultdict
import csv
from itertools import zip_longest
import json
import math
from pathlib import Path
from statistics import fmean
import sys

from allocation_report import pair, profile
from cash_allocation import COMPONENTS, FUNDS
from flowaccount_grid import FLOW_ARMS, configs as flow_configs
from prefund_grid import CAP
from verify import EX924_FIRST, EX924_LAST, hac, key, nums, read, require, sha

EPS = 1.0e-6
CASH_PCT = 3
ARM_NAMES = tuple(f"priority2_5_c3_{t}" for t, _ in FLOW_ARMS)
ACCOUNT_KEYS = (
    "base_reserve", "base_buy", "base_sell", "active_reserve", "reserved_unused",
    "head_reserve", "tail_reserve", "entry_buy", "exit_sell", "matched_long",
    "impact", "cost", "cash_released", "target_transfer_yuan",
    "tail_submitted_yuan", "tail_filled_yuan", "q15_submitted_yuan", "q15_filled_yuan",
    "q3_submitted_yuan", "q3_filled_yuan", "tail_clipped_yuan", "q3_clipped_yuan",
)

EXPECTED_PREFUND_SHAS = {
    "pilot": {
        "daily.csv": "87f50a9ab875d1b82a4328132b65dae23cef64767b96a9e1bc3caf0256bba226",
        "daily.csv.cash.csv": "d37ae25342e1ee1863bed82610d9b49cff3d0a23ad1b34f0c0aecf942e94ace4",
        "daily.csv.d5.csv": "8c889769af0099b98f96cc29980e7d546ebb6653537d8737622ca0265ac5a5c3",
        "daily.csv.orders.csv": "ba3b847a9a06757d000a368a0036314df62cbece1c94480235e7c211b410ebbb",
        "daily.csv.sales.csv": "b77a795197d08ac3890f47ddbd90dca68d236f1b5c6ef9a345dbaebd1272530c",
        "daily.csv.slots.csv": "e8200de1ca45a6408c97be92358146b97a23a8880908c830c4c2d1082a5f0c4e",
    },
    "full": {
        "daily.csv": "e50b6f82f99d57f3ce0fe4a0b6c596534340215574e821c600c7b2cd84a12028",
        "daily.csv.cash.csv": "e823dc3f9d2af7f77230a0f148064f401ac3a2b5a9002360d8fc2e44ee6228f3",
        "daily.csv.d5.csv": "35d5f50b3e904c7062d560bdf66dd5b016aca9dfa2e027649c5c235c713cd019",
        "daily.csv.orders.csv": "a21a3562f0450e445ab4786fae8877500f2ad1a718a05dc97c758aae7786b123",
        "daily.csv.sales.csv": "25159c44450bb30abb409ec090dbeff51fa182e647107ee9a05fcd4c9b75a0d8",
        "daily.csv.slots.csv": "886be0461302538ae61561075e8a675ce2bfb64097194c767aaed9fdf47dedc5",
    },
}


def flow_period_rows(arr):
    """5 个固定汇报分段：dev_308 / eval_248 / other_188 / old_last60 / dev_ex20_ex924。"""
    require(len(arr) == 308, f"expected 308 rows, got {len(arr)}")
    outside = lambda x: not (EX924_FIRST <= x["date"] <= EX924_LAST)
    slices = {
        "dev_308": arr,
        "eval_248": arr[60:],
        "other_188": arr[60:248],
        "old_last60": arr[248:],
        "dev_ex20_ex924": [x for x in arr[20:] if outside(x)],
    }
    require(len(slices["eval_248"]) == 248 and len(slices["other_188"]) == 188 and len(slices["old_last60"]) == 60,
            "eval slice lengths")
    require(len(slices["dev_ex20_ex924"]) == 282, f"core slice length {len(slices['dev_ex20_ex924'])}")
    return slices


def verify_baseline_shas(base_root, phase):
    expected = EXPECTED_PREFUND_SHAS[phase]
    actual = {}
    for fname, exp_sha in expected.items():
        p = base_root / fname
        require(p.exists(), f"missing baseline file {p}")
        got = sha(p)
        require(got == exp_sha, f"baseline SHA mismatch on {phase}/{fname}: got {got}, expected {exp_sha}")
        actual[fname] = got
    return actual


def verify_arm_a_vs_baseline(flow_root, base_root):
    """核对 priority2_5_c3_A 与原 prefund priority2_5_c3 在 6 份账簿文件上逐行逐位一致。"""
    counts = {}
    for fname in ("daily.csv", "daily.csv.d5.csv", "daily.csv.cash.csv",
                  "daily.csv.sales.csv", "daily.csv.slots.csv", "daily.csv.orders.csv"):
        def _iter_arm(path, arm_name):
            with path.open("rt", encoding="utf-8", newline="") as f:
                header = next(f)
                yield header
                for line in f:
                    parts = line.split(",", 2)
                    if parts[1] == arm_name:
                        yield parts[0] + "," + parts[2]
        n = 0
        for a_line, b_line in zip_longest(_iter_arm(flow_root / fname, "priority2_5_c3_A"),
                                          _iter_arm(base_root / fname, "priority2_5_c3")):
            require(a_line == b_line, f"Arm A vs baseline priority2_5_c3 mismatch in {fname} row {n}")
            n += 1
        counts[fname] = n - 1
    return counts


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
    require(len(matched) == 7, f"expected 7 prefix ledger+flow_audit files, got {len(matched)}")
    return matched


def load_flowaccount(root):
    audit = json.loads((root / "d5a-metrics.json").read_bytes())["audit"]
    rows = {}
    for r in read(root / "daily.csv"):
        require(key(r) not in rows, "unique daily account")
        rows[key(r)] = nums(r)
    for r in read(root / "daily.csv.d5.csv"):
        rows[key(r)].update(nums(r))
    flow_audit = {}
    for r in read(root / "daily.csv.flow_audit.csv"):
        k = key(r)
        require(k not in flow_audit, "unique flow_audit key")
        fa = nums(r)
        require(int(fa["same_overnight_head_ok"]) == 1 and int(fa["poison_invariance_ok"]) == 1,
                f"flow_audit gate failed on {k}")
        flow_audit[k] = fa
    require(rows.keys() == flow_audit.keys(), "flow_audit key coverage")

    expected = {(r[0], r[1]) for r in flow_configs()}
    require(audit["accounts"] == 4 and {(arm, cap) for _, arm, cap in rows} == expected, "flowaccount grid")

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
        fa = flow_audit[date, arm, cap]
        r["ret"] = r["nav"] / prev - 1.0
        r["net"] = r["ret"] - r["index2000"]
        r["ex"] = r["net"] - r["future_basis"] / prev
        r["direct_bp"] = r["positive_direct"] / prev * 1e4
        r["carry_bp"] = r["buy_carry"] / prev * 1e4
        r["basis_bp"] = r["future_basis"] / prev * 1e4
        r["unused"] = r["buffer_available"] - r["buy_spent"]
        r["t0_bp"] = r["carry_bp"] + r["direct_bp"]
        r["cost"] = r["entry_buy"] * 0.00009 + r["exit_sell"] * 0.00059
        r["fa"] = fa
        r["cash_released"] = fa["cash_released_yuan"]
        r["target_transfer_yuan"] = fa["target_transfer_yuan"]
        r["tail_submitted_yuan"] = fa["tail_submitted_yuan"]
        r["tail_filled_yuan"] = fa["tail_filled_yuan"]
        r["q15_submitted_yuan"] = fa["q15_submitted_yuan"]
        r["q15_filled_yuan"] = fa["q15_filled_yuan"]
        r["q3_submitted_yuan"] = fa["q3_submitted_yuan"]
        r["q3_filled_yuan"] = fa["q3_filled_yuan"]
        r["tail_clipped_yuan"] = fa["tail_clipped_yuan"]
        r["q3_clipped_yuan"] = fa["q3_clipped_yuan"]

        g = slots[date, arm, cap]
        require(len(g) == r["selected_top"] == r["pre_filter_top"], "fixed slots")
        budget = r["buy_budget"]
        cash_rel = fa["cash_released_yuan"]
        require(abs(sum(v[4] for v in g.values()) + cash_rel - budget) < 1e-5,
                f"allocation+cash_released != budget on {(date, arm)}")
        require(abs(sum(v[5] for v in g.values()) - r["buy_spent"]) < 1e-6, "spend total")
        require(sum(v[5] > 0 for v in g.values()) == r["traded_top"], "fill total")
        for _, (_, blocked, submitted, _, alloc, paid) in g.items():
            require(0.0 <= paid <= alloc + 1e-7, "slot paid <= alloc")
            require(not blocked, "no clear0934 blocks in flowaccount")
            require(not paid or submitted, "fill without order")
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


def audit_orders_flow(root, accounts):
    daily = {}
    for (arm, cap), arr in accounts.items():
        for r in arr:
            daily[r["date"], arm, cap] = r
            r.update(
                base_reserve=0.0, active_reserve=0.0, head_reserve=0.0, tail_reserve=0.0,
                base_orders=0, repair_orders=0, plan={}, base_paid=0.0, active_paid=0.0,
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
        require(phase <= kind <= 3, "repair, reduction, build and active sequence")
        phase = kind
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


def audit_funds_flow(accounts):
    largest = 0.0
    smallest = float("inf")
    for arm in ARM_NAMES:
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

            target = prev * CASH_PCT / 100.0
            before = r["base_paid"]
            committed = r["base_reserve"]
            require(before <= committed + EPS and committed <= free + EPS, "base commitment")
            available = max(0.0, min(target, free - committed))
            require(r["reverse_released"] == 0 and before >= -EPS and (before + r["active_paid"]) <= free + EPS,
                    "prefunded buys")
            budget = min(available, r["buy_requested"])
            err = max(abs(r["buffer_available"] - available), abs(budget - r["buy_budget"]),
                      abs(r["entry_buy"] * 1.00009 - r["buy_spent"]))
            require(err < 1e-6, "cash reconciliation")
            r.update(
                cash_target=target, prior_buys=before, unavailable=target - available,
                outside_budget=available - budget,
                head_unspent=r["head_alloc"] - r["head_paid"],
                tail_unspent=r["tail_alloc"] - r["tail_paid"],
                confirm_error=err,
            )
            # Idle funds = head_unspent + tail_unspent + cash_released (Arm C) + outside_budget!
            idle_err = abs(r["head_unspent"] + r["tail_unspent"] + r["cash_released"] + r["outside_budget"] - r["unused"])
            require(idle_err < 1e-5, f"idle funds error {idle_err} on {r['date']} {arm}")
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


def reconcile_with_quote_table(accounts, quote_csv_path):
    """核对实际账簿 2%-5% 尾部名单与报价日表分母差及缺特征数。"""
    q_by_date = {}
    with Path(quote_csv_path).open("rt", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            q_by_date[r["date"]] = r
    arr_a = accounts["priority2_5_c3_A", CAP]
    require(len(arr_a) == len(q_by_date) + 1, "308 ledger days == day0 + 307 quote days")
    exact_tail_n_days = 0
    diff_tail_n_days = 0
    exact_group_count_days = 0
    totals = Counter()
    for r in arr_a:
        fa = r["fa"]
        d = r["date"]
        totals["ledger_tail_slots"] += int(fa["tail_n"])
        totals["mapped_q1"] += int(fa["tail_q1"])
        totals["mapped_q2"] += int(fa["tail_q2"])
        totals["mapped_q3"] += int(fa["tail_q3"])
        totals["mapped_q4"] += int(fa["tail_q4"])
        totals["mapped_q5"] += int(fa["tail_q5"])
        totals["unmapped_total"] += int(fa["tail_unmapped"])
        totals["unmapped_not_in_quote_pool"] += int(fa["unmapped_not_in_quote_pool"])
        totals["unmapped_in_quote_head"] += int(fa["unmapped_in_quote_head"])
        totals["unmapped_missing_ordersize"] += int(fa["unmapped_missing_ordersize"])
        totals["unmapped_other"] += int(fa["unmapped_other"])
        if d not in q_by_date:
            require(d == "2024-07-01" and int(fa["tail_n"]) == 0, "cold-start day 0 empty tail")
            continue
        qr = q_by_date[d]
        q_width = int(qr["width"])
        totals["quote_tail_slots"] += q_width
        if int(fa["tail_n"]) == q_width:
            exact_tail_n_days += 1
        else:
            diff_tail_n_days += 1
        if (
            int(fa["tail_q1"]) + int(fa["tail_q5"]) == int(qr["n_q15"])
            and int(fa["tail_q3"]) == int(qr["n_q3"])
            and int(fa["tail_q2"]) + int(fa["tail_q4"]) == int(qr["n_q24"])
            and int(fa["tail_unmapped"]) == int(qr["n_unmapped"])
        ):
            exact_group_count_days += 1
    return dict(
        quote_evaluable_days=len(q_by_date),
        exact_tail_n_days=exact_tail_n_days,
        diff_tail_n_days=diff_tail_n_days,
        exact_group_count_days=exact_group_count_days,
        totals=dict(totals),
    )


def arm_card(arr):
    out = profile(arr)
    out.update({k: fmean(r[k] for r in arr) for k in (*FUNDS, *COMPONENTS, "buffer_pct", *ACCOUNT_KEYS)})
    out.update(
        tail_slots=int(sum(r["selected_top"] - r["head_count"] for r in arr)),
        cash_short_days=sum(r["unavailable"] > 1e-6 for r in arr),
        max_confirm_error=max(r["confirm_error"] for r in arr),
        active_flow_days=int(sum(int(r["fa"]["active_day"]) for r in arr)),
        tail_clipped_slots=int(sum(int(r["fa"]["tail_clipped_slots"]) for r in arr)),
        q15_clipped_slots=int(sum(int(r["fa"]["q15_clipped_slots"]) for r in arr)),
        q3_clipped_slots=int(sum(int(r["fa"]["q3_clipped_slots"]) for r in arr)),
        q15_orig_zero=int(sum(int(r["fa"]["q15_orig_zero"]) for r in arr)),
        q15_orig_1lot=int(sum(int(r["fa"]["q15_orig_1lot"]) for r in arr)),
        q15_orig_ge2lot=int(sum(int(r["fa"]["q15_orig_ge2lot"]) for r in arr)),
        q15_protected_1lot=int(sum(int(r["fa"]["q15_protected_1lot"]) for r in arr)),
        q15_orders=int(sum(int(r["fa"]["q15_orders"]) for r in arr)),
        q15_fills=int(sum(int(r["fa"]["q15_fills"]) for r in arr)),
        q3_orders=int(sum(int(r["fa"]["q3_orders"]) for r in arr)),
        q3_fills=int(sum(int(r["fa"]["q3_fills"]) for r in arr)),
        sum_target_transfer_yuan=float(sum(r["target_transfer_yuan"] for r in arr)),
        sum_cash_released_yuan=float(sum(r["cash_released"] for r in arr)),
        sum_tail_submitted_yuan=float(sum(r["tail_submitted_yuan"] for r in arr)),
        sum_tail_filled_yuan=float(sum(r["tail_filled_yuan"] for r in arr)),
        sum_q15_submitted_yuan=float(sum(r["q15_submitted_yuan"] for r in arr)),
        sum_q15_filled_yuan=float(sum(r["q15_filled_yuan"] for r in arr)),
        sum_q3_submitted_yuan=float(sum(r["q3_submitted_yuan"] for r in arr)),
        sum_q3_filled_yuan=float(sum(r["q3_filled_yuan"] for r in arr)),
        sum_tail_clipped_yuan=float(sum(r["tail_clipped_yuan"] for r in arr)),
        sum_q3_clipped_yuan=float(sum(r["q3_clipped_yuan"] for r in arr)),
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
    out["ex_hac"] = hac([r["ex"] for r in arr])
    out["net_hac"] = hac([r["net"] for r in arr])
    return out


def contrast_flow(left, right):
    result = pair(left, right)
    result.update({
        k: fmean(x[k] - y[k] for x, y in zip(left, right, strict=True))
        for k in (*FUNDS, *COMPONENTS, *ACCOUNT_KEYS)
    })
    result["non_t0_bp"] = result["net"] - result["t0_bp"]
    # Add daily bp HAC(5) + monthly detail for ex and t0_bp
    for col, mult in (("ex", 1e4), ("net", 1e4), ("t0_bp", 1.0)):
        delta = [(x[col] - y[col]) * mult for x, y in zip(left, right, strict=True)]
        h = hac(delta)
        ci_daily = [v / 242.0 for v in h["hac95"]]
        m = defaultdict(list)
        for row, val in zip(left, delta):
            m[row["date"][:7]].append(val)
        result[f"{col}_daily_bp_mean"] = fmean(delta)
        result[f"{col}_daily_bp_hac95"] = ci_daily
        result[f"{col}_annual_pct"] = h["annual"] / 100.0
        result[f"{col}_months_bp"] = {k: fmean(v) for k, v in sorted(m.items())}

    extra = Counter()
    names, all_left, all_right = set(), set(), set()
    tail_left, tail_right = set(), set()
    for x, y in zip(left, right, strict=True):
        a, b = x["plan"], y["plan"]
        f = {i for i, v in a.items() if v[2] > 0}
        g = {i for i, v in b.items() if v[2] > 0}
        h = {i for i, v in a.items() if v[0]}
        require(h == {i for i, v in b.items() if v[0]}, "same head prefix")
        extra["new_fills"] += len(f - g)
        extra["lost_fills"] += len(g - f)
        extra["new_tail_fills"] += len(f - g - h)
        extra["lost_tail_fills"] += len(g - f - h)
        extra["new_head_fills"] += len((f - g) & h)
        extra["lost_head_fills"] += len((g - f) & h)
        extra["net_fills"] += len(f) - len(g)
        names.update(f - g)
        all_left.update(f)
        all_right.update(g)
        tail_left.update(f - h)
        tail_right.update(g - h)
        changed = [i for i in h if a[i][1] != b[i][1]]
        extra["head_changed_orders"] += len(changed)
        extra["head_changed_days"] += int(bool(changed))
        extra["head_changed_allocations"] += sum(abs(a[i][3] - b[i][3]) > EPS for i in h)
        extra["head_abs_share_delta"] += sum(abs(a[i][1] - b[i][1]) for i in h)
        extra["head_abs_paid_delta"] += sum(abs(a[i][4] - b[i][4]) for i in h)
        # Tail coverage loss check
        extra["tail_orders_delta"] += int(x["tail_orders"] - y["tail_orders"])
        extra["tail_fills_delta"] += int(x["tail_fills"] - y["tail_fills"])
        extra["remaining_names_delta"] += int(x["remaining_names"] - y["remaining_names"])

    result["path"] = dict(
        extra,
        distinct_additions=len(names),
        distinct_all_left=len(all_left),
        distinct_all_right=len(all_right),
        distinct_tail_left=len(tail_left),
        distinct_tail_right=len(tail_right),
        never_filled_by_reference=len(all_left - all_right),
        only_filled_by_reference=len(all_right - all_left),
        tail_never_filled_by_reference=len(tail_left - tail_right),
        tail_only_filled_by_reference=len(tail_right - tail_left),
    )
    return result


def write_paired_daily_csv(out_path, accounts):
    """写出 308 日无证券维度逐日配对组合 CSV（供主控独立复算全部切片、HAC5 与删月）。"""
    by_tag = {tag: accounts[f"priority2_5_c3_{tag}", CAP] for tag, _ in FLOW_ARMS}
    n = len(by_tag["A"])
    for tag in ("B", "C", "D"):
        require(len(by_tag[tag]) == n, "same session count")

    fieldnames = [
        "date", "month", "day_idx", "in_eval_248", "in_other_188", "in_old_last60", "in_dev_ex20_ex924",
        "active_flow_day", "tail_n", "tail_q1", "tail_q2", "tail_q3", "tail_q4", "tail_q5", "tail_unmapped",
        "unmapped_not_in_quote_pool", "unmapped_in_quote_head", "unmapped_missing_ordersize", "unmapped_other",
    ]
    for tag in ("A", "B", "C", "D"):
        for col in (
            "ex_bp", "net_bp", "ret_bp", "t0_bp", "direct_bp", "carry_bp", "cash_bp", "base_bp",
            "im_beta_bp", "basis_bp", "buy_budget", "buy_spent", "unused", "cash_released",
            "target_transfer_yuan", "tail_submitted_yuan", "tail_filled_yuan",
            "q15_submitted_yuan", "q15_filled_yuan", "q3_submitted_yuan", "q3_filled_yuan",
            "tail_clipped_slots", "q3_clipped_slots", "tail_clipped_yuan", "q3_clipped_yuan",
            "q15_protected_1lot", "head_orders", "head_fills", "tail_orders", "tail_fills",
            "remaining_names", "carry_abs",
        ):
            fieldnames.append(f"{tag}_{col}")
    for tag in ("B", "C", "D"):
        for col in ("ex_bp", "net_bp", "t0_bp", "direct_bp", "carry_bp", "cash_bp", "base_bp", "im_beta_bp", "basis_bp"):
            fieldnames.append(f"{tag}_minus_A_{col}")

    part = out_path.with_suffix(".tmp")
    with part.open("wt", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for t in range(n):
            ra = by_tag["A"][t]
            d = ra["date"]
            fa = ra["fa"]
            row = dict(
                date=d,
                month=d[:7],
                day_idx=t,
                in_eval_248=int(t >= 60),
                in_other_188=int(60 <= t < 248),
                in_old_last60=int(t >= 248),
                in_dev_ex20_ex924=int(t >= 20 and not (EX924_FIRST <= d <= EX924_LAST)),
                active_flow_day=int(fa["active_day"]),
                tail_n=int(fa["tail_n"]),
                tail_q1=int(fa["tail_q1"]),
                tail_q2=int(fa["tail_q2"]),
                tail_q3=int(fa["tail_q3"]),
                tail_q4=int(fa["tail_q4"]),
                tail_q5=int(fa["tail_q5"]),
                tail_unmapped=int(fa["tail_unmapped"]),
                unmapped_not_in_quote_pool=int(fa["unmapped_not_in_quote_pool"]),
                unmapped_in_quote_head=int(fa["unmapped_in_quote_head"]),
                unmapped_missing_ordersize=int(fa["unmapped_missing_ordersize"]),
                unmapped_other=int(fa["unmapped_other"]),
            )
            for tag in ("A", "B", "C", "D"):
                r = by_tag[tag][t]
                require(r["date"] == d, "date align")
                rfa = r["fa"]
                vals = dict(
                    ex_bp=r["ex"] * 1e4,
                    net_bp=r["net"] * 1e4,
                    ret_bp=r["ret"] * 1e4,
                    t0_bp=r["t0_bp"],
                    direct_bp=r["direct_bp"],
                    carry_bp=r["carry_bp"],
                    cash_bp=r["cash_bp"],
                    base_bp=r["base_bp"],
                    im_beta_bp=r["im_beta_bp"],
                    basis_bp=r["basis_bp"],
                    buy_budget=r["buy_budget"],
                    buy_spent=r["buy_spent"],
                    unused=r["unused"],
                    cash_released=r["cash_released"],
                    target_transfer_yuan=r["target_transfer_yuan"],
                    tail_submitted_yuan=r["tail_submitted_yuan"],
                    tail_filled_yuan=r["tail_filled_yuan"],
                    q15_submitted_yuan=r["q15_submitted_yuan"],
                    q15_filled_yuan=r["q15_filled_yuan"],
                    q3_submitted_yuan=r["q3_submitted_yuan"],
                    q3_filled_yuan=r["q3_filled_yuan"],
                    tail_clipped_slots=int(rfa["tail_clipped_slots"]),
                    q3_clipped_slots=int(rfa["q3_clipped_slots"]),
                    tail_clipped_yuan=r["tail_clipped_yuan"],
                    q3_clipped_yuan=r["q3_clipped_yuan"],
                    q15_protected_1lot=int(rfa["q15_protected_1lot"]),
                    head_orders=int(r["head_orders"]),
                    head_fills=int(r["head_fills"]),
                    tail_orders=int(r["tail_orders"]),
                    tail_fills=int(r["tail_fills"]),
                    remaining_names=int(r["remaining_names"]),
                    carry_abs=r["carry_abs"],
                )
                for col, v in vals.items():
                    row[f"{tag}_{col}"] = repr(float(v)) if isinstance(v, float) else v
            for tag in ("B", "C", "D"):
                for col in ("ex_bp", "net_bp", "t0_bp", "direct_bp", "carry_bp", "cash_bp", "base_bp", "im_beta_bp", "basis_bp"):
                    row[f"{tag}_minus_A_{col}"] = repr(float(row[f"{tag}_{col}"]) - float(row[f"A_{col}"]))
            writer.writerow(row)
    part.replace(out_path)
    return sha(out_path)


def summarize(flow_root, base_root, phase, quote_csv=None, out_json=None, out_csv=None):
    require(phase in ("pilot", "full"), "phase")
    n = 24 if phase == "pilot" else 308
    base_shas = verify_baseline_shas(base_root, phase)
    accounts, audit = load_flowaccount(flow_root)
    require(audit["daily_rows"] == 4 * n and audit["accounts"] == 4 and not audit["t_plus_1_violations"],
            "independent ledger")
    orders_audit = audit_orders_flow(flow_root, accounts)
    funds_audit = audit_funds_flow(accounts)
    arm_a_parity = verify_arm_a_vs_baseline(flow_root, base_root)

    result = dict(
        schema="flowaccount-v7-report",
        phase=phase,
        sessions=n,
        clock_basis="event_clock_[09:30,09:35)_only",
        r_clock_certified=False,
        live_trading_claim=False,
        baseline_prefund_shas_verified=base_shas,
        arm_a_exact_parity_with_baseline_priority2_5_c3=arm_a_parity,
        audit=audit,
        proofs={p.name: sha(p) for p in sorted(flow_root.glob("daily.csv*"))},
        orders=orders_audit,
        funds=funds_audit,
        gates=dict(
            prefix_account_days=4 * n,
            price_probes=4 * n,
            capacity_probes=4 * n,
            same_overnight_head_comparisons=4 * n,
            rank_mismatches=0,
            order_mismatches=0,
        ),
    )

    if phase == "full":
        pilot_root = flow_root.parent / "pilot"
        result["prefix_rows"] = prefix_matches(flow_root, pilot_root)
        if quote_csv is not None:
            result["denominator_reconciliation_vs_quote_table"] = reconcile_with_quote_table(accounts, quote_csv)

        slices = {name: flow_period_rows(accounts[name, CAP]) for name in ARM_NAMES}
        profiles, paired = {}, {}
        for tag in ("dev_308", "eval_248", "other_188", "old_last60", "dev_ex20_ex924"):
            for name in ARM_NAMES:
                profiles[f"{name}:{tag}"] = arm_card(slices[name][tag])
            for left_name in ("priority2_5_c3_B", "priority2_5_c3_C", "priority2_5_c3_D"):
                paired[f"{left_name}-priority2_5_c3_A:{tag}"] = contrast_flow(
                    slices[left_name][tag], slices["priority2_5_c3_A"][tag]
                )
        # Verify exact priority2_5_c3_A anchors on dev_308
        pa = profiles["priority2_5_c3_A:dev_308"]
        require(
            pa["all"]["selected"] == 19567 and pa["all"]["orders"] == 18532 and pa["all"]["fills"] == 18486
            and pa["head"]["selected"] == 7981 and pa["head"]["orders"] == 7894
            and pa["tail"]["selected"] == 11586 and pa["tail"]["orders"] == 10638,
            f"Arm A baseline anchor mismatch: {pa['all']} {pa['head']} {pa['tail']}",
        )
        result["baseline_anchors_verified_exact"] = True
        result["profiles"] = profiles
        result["paired"] = paired
        if out_csv is not None:
            result["flowaccount_daily_csv"] = Path(out_csv).name
            result["flowaccount_daily_csv_sha256"] = write_paired_daily_csv(Path(out_csv), accounts)

    if out_json is not None:
        out_p = Path(out_json)
        part = out_p.with_suffix(".tmp")
        part.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        part.replace(out_p)
    return result


if __name__ == "__main__":
    flow_root = Path(sys.argv[1])
    base_root = Path(sys.argv[2])
    phase = sys.argv[3]
    out_json = Path(sys.argv[4])
    quote_csv = Path(sys.argv[5]) if len(sys.argv) > 5 and sys.argv[5] != "-" else None
    out_csv = Path(sys.argv[6]) if len(sys.argv) > 6 and sys.argv[6] != "-" else None
    res = summarize(flow_root, base_root, phase, quote_csv=quote_csv, out_json=out_json, out_csv=out_csv)
    print(json.dumps({
        "phase": phase,
        "baseline_shas_ok": len(res["baseline_prefund_shas_verified"]) == 6,
        "arm_a_parity_rows": res["arm_a_exact_parity_with_baseline_priority2_5_c3"],
        "max_confirm_error": res["funds"]["max_confirm_error"],
        "min_slack": res["funds"]["min_slack"],
        "gates": res["gates"],
    }))
