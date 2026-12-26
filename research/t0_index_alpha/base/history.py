"""Read only the three accepted Dev account disclosures. No order reconstruction."""

import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import fmean, stdev

from 因子.algobench.native.d5_twoway_ledger.verify import hac

from .gate import publish
from .ledger import FILES, agree, book, require, sha

ROOT = Path("E:/MG/_TaskRuntime/sirui/active/t0-live-20261221/wangly")
OUTPUT = Path(__file__).resolve().parent / ".pytest_cache" / "history-308.json"
SIZES = {"cashfive": 902419, "cashbridge": 781364, "headfirst": 626152}
CALENDAR = "62b2d0dcb538b40c3b7d2687314e84992e37a672a28a81f1df2f0ba2dcc3d02e"
CAP = 100_000_000
ARMS = {
    "cashbridge": ("c2_on", "c2_off", "c3_on", "c3_off"),
    "cashfive": tuple(
        f"{a}_c{c}" for c in (3, 5) for a in ("base", "eq2", "eq5", "p5")
    ),
    "headfirst": ("eq2", "C", "E", "F"),
}
PAIRS = [
    ("c3_on", "c3_off"),
    ("c2_on", "c2_off"),
    ("E", "eq2"),
    ("F", "E"),
    ("F", "C"),
    ("C", "E"),
    ("E", "base_c3"),
    ("F", "base_c3"),
    ("p5_c5", "p5_c3"),
]
for cash in (3, 5):
    PAIRS.extend(
        (f"{a}_c{cash}", f"{b}_c{cash}")
        for a, b in (
            ("eq2", "base"),
            ("eq5", "base"),
            ("p5", "base"),
            ("p5", "eq2"),
            ("p5", "eq5"),
        )
    )
PARTS = ("cash", "base", "im_beta", "direct", "carry", "basis")


def calendar(days):
    require(
        len(days) == 308
        and days == sorted(set(days))
        and days[0] == "2024-07-01"
        and days[-1] == "2025-09-30"
        and sha("\n".join(days).encode()) == CALENDAR
        and sha(("\n".join(days) + "\n").encode())
        == "129ea9b7588bf3cd48d049655cad98b529903941df38d1ea0b99ea0e72efad94",
        "signed Dev calendar",
    )


def load():
    verified = {}
    for key, (pin, _) in FILES.items():
        path = ROOT / key / (key + "-daily.csv")
        require(
            path.resolve() == path and path.stat().st_size == SIZES[key],
            "source identity",
        )
        raw = path.read_bytes()
        require(sha(raw) == pin, "source fingerprint")
        lines = raw.splitlines()
        calendar([line.partition(b",")[0].decode("ascii") for line in lines[1:]])
        verified[key] = lines
    return {
        k: list(csv.DictReader(line.decode("utf-8-sig") for line in lines))
        for k, lines in verified.items()
    }


def rates(prev, close, index, basis):
    # Remove the day's basis in yuan without restarting the observed account.
    require(prev > 0 and close > 0, "NAV")
    pnl = close - prev
    total = pnl * 1e4 / prev
    return {
        "nav_net": total,
        "nav_ex": total - basis,
        "rel_net": total - index,
        "rel_ex": total - index - basis,
        "fixed_net": pnl * 1e4 / CAP,
        "fixed_ex": (pnl - basis * prev / 1e4) * 1e4 / CAP,
    }


def path(rows, arm, bridge):
    previous = CAP
    vectors = defaultdict(list)
    for row in rows:

        def v(k, row=row):
            return float(row[arm + "_" + k])

        _, net, ex = book(row, arm, previous)
        fields = (
            PARTS
            if bridge
            else (
                "cash_drag",
                "base_alpha",
                "im_beta",
                "t0_direct",
                "t0_carry",
                "im_basis",
            )
        )
        parts = {k: v(f + "_bp") for k, f in zip(PARTS, fields, strict=True)}
        out = rates(v("prev_nav"), v("nav"), float(row["index2000_bp"]), parts["basis"])
        agree(out["rel_net"], net, 1e-7)
        agree(out["rel_ex"], ex, 1e-7)
        if bridge:
            agree(out["nav_net"], v("ret_bp"), 1e-7)
        if arm.endswith("_off") or arm.startswith("base_"):
            for k in ("remaining_names", "head_fills", "tail_fills"):
                agree(v(k), 0)
            agree(parts["direct"], 0)
            agree(parts["carry"], 0)
        if not bridge:
            out["tick1"] = v("t0_tick1_fee_bp")
            out["stress_ex"] = out["rel_ex"] - out["tick1"]
        out.update(parts)
        out["entry"] = v(
            "entry_buy"
            if bridge or arm.endswith(("_c3", "_c5"))
            else "entry_buy_ex_fee"
        )
        out["close"] = previous = v("nav")
        for k, value in out.items():
            require(math.isfinite(value), "nonfinite component")
            vectors[k].append(value)
    agree(math.fsum(vectors["fixed_net"]), (previous - CAP) * 1e4 / CAP, 1e-6)
    return dict(vectors)


def minus(a, b):
    return [x - y for x, y in zip(a, b, strict=True)]


def match(values, expected):
    for x, y in zip(values, expected, strict=True):
        agree(x, y, 1e-7)


def drawdown(values):
    peak = wealth = 1.0
    worst = 0.0
    for v in values:
        wealth *= 1 + v / 1e4
        peak = max(peak, wealth)
        worst = min(worst, wealth / peak - 1)
    return worst * 1e4


def interval(x):
    return [v / 242 for v in hac(x)["hac95"]]


def means(v):
    return {k: fmean(x) for k, x in v.items() if k not in ("entry", "close")}


def account(v):
    return {
        **means(v),
        "no_entry_days": v["entry"].count(0),
        "final_nav": v["close"][-1],
        "te_annual_bp": {
            k: stdev(v[k]) * math.sqrt(242) for k in ("rel_net", "rel_ex")
        },
        "mdd_bp": {
            k: drawdown(v[k]) for k in ("rel_net", "rel_ex", "nav_net", "nav_ex")
        },
    }


def check_pair(tables, left, right, d):
    def check(src, prefix, pairs):
        for actual, field in pairs.items():
            match(d[actual], (float(r[prefix + field + "_bp"]) for r in tables[src]))

    if left in ("c3_on", "c2_on"):
        check(
            "cashbridge",
            left + "_minus_off_",
            {**{k: k for k in PARTS}, "rel_net": "net", "rel_ex": "ex"},
        )
        match(
            [x + y for x, y in zip(d["direct"], d["carry"], strict=True)],
            (float(r[left + "_minus_off_t0_bp"]) for r in tables["cashbridge"]),
        )
    tag = {
        ("E", "eq2"): "E_eq2",
        ("F", "E"): "FE",
        ("F", "C"): "FC",
        ("C", "E"): "CE",
    }.get((left, right))
    if tag:
        check(
            "headfirst",
            tag + "_",
            {"rel_ex": "ex0", "stress_ex": "ex1_0t", "rel_net": "net0"},
        )


def reconcile(tables):
    require(set(tables) == set(ARMS), "sources")
    days = [r["date"] for r in tables["cashbridge"]]
    calendar(days)
    index = [float(r["index2000_bp"]) for r in tables["cashbridge"]]
    arms = {}
    for src, names in ARMS.items():
        rows = tables[src]
        require(days == [r["date"] for r in rows], "aligned dates")
        match(index, (float(r["index2000_bp"]) for r in rows))
        for arm in names:
            arms[arm] = path(rows, arm, src == "cashbridge")
    for left, right in (("c3_on", "p5_c3"), ("c3_off", "base_c3"), ("eq2", "eq2_c3")):
        for field in arms[left].keys() & arms[right].keys():
            match(arms[left][field], arms[right][field])
    pairs = {}
    for left, right in PAIRS:
        a, b = arms[left], arms[right]
        d = {k: minus(a[k], b[k]) for k in a.keys() & b.keys()}
        check_pair(tables, left, right, d)
        match(d["nav_net"], d["rel_net"])
        match(d["nav_ex"], d["rel_ex"])
        details = means(d)
        details["hac5_95"] = {
            k: interval(d[k])
            for k in ("rel_net", "rel_ex", "fixed_net", "fixed_ex", "stress_ex")
            if k in d
        }
        details["zero_ex_days"] = sum(abs(x) < 1e-10 for x in d["rel_ex"])
        if left == "c3_on":
            months = defaultdict(list)
            for date, x in zip(days, d["rel_ex"], strict=True):
                months[date[:7]].append(x)
            details["monthly_ex"] = {m: fmean(x) for m, x in months.items()}
            details["ex_without_direction"] = fmean(minus(d["rel_ex"], d["im_beta"]))
            details["ex_last60"] = fmean(d["rel_ex"][-60:])
            details["on_rel_ex_ci"] = interval(a["rel_ex"])
        pairs[left + "-" + right] = details
    return {
        "scope": "historical_H_only",
        "trading_eligible": False,
        "new_trials": 0,
        "historical_commit": "305adb2654cceff868eed57108dac061fd320843",
        "sources": {k: p[0] for k, p in FILES.items()},
        "calendar_sha256": CALENDAR,
        "calendar": [days[0], days[-1], len(days)],
        "account_days": len(days) * len(arms),
        "index2000_mean_bp": fmean(index),
        "accounts": {k: account(v) for k, v in arms.items()},
        "pairs": pairs,
        "unverified": [
            "independent_index_and_IM",
            "orders_and_clock",
            "95_5_20261225",
            "W2",
            "same_inventory_X_minus_D",
        ],
    }


def emit(result, target):
    target.parent.mkdir(exist_ok=True, parents=True)
    publish(target, result)
    return sha(target.read_bytes())


if __name__ == "__main__":
    result = reconcile(load())
    print(
        json.dumps(
            {
                "sha256": emit(result, OUTPUT),
                "days": result["calendar"],
                "receipt": str(OUTPUT),
            }
        )
    )
