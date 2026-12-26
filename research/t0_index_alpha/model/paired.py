"""Frozen XSHE rank substitutions using signed fixed-size fills only."""

import json
import math
from pathlib import Path
from types import SimpleNamespace

from . import marked as m
from . import scores as s
from .cached import check, digest, file_sha256, p
from .marked import c

ROOT = Path("/tmp/wangly-t0ia-model-w10")
PINS = {
    "proof": {
        "model-w10-handoff": "787d26650a6321d2066a8f6e2e84d1e39e2cf7e7c7decfe9d58e4390d8f3e624",
        "model-w9-verified": "45098b12089f7d2a6c73f252c1d72e12f9bcd1b1959253c3564fb38211518e0d",
        "model-w9-source-proof": "def08733f7dc5f9dc99882dfab5833702b35e642e86bfc46d348789ac7cc4289",
        "model-w8-handoff": "a4424e37f22f30d1e2733d79a3ba5ae94eeab7bacde7cfc2811b9a629d916670",
        "model-close-sources-verified": "9f8679446528b6bed644be992971f9254bd4be6eaf2c0d4f1a0c86888b299738",
        "score-contract-v1": "a685414432b1f53215eba3b1e2c42b7142f869b3a3d5a01481254105fa4f9dc5",
        "join-w9-supplement": "64818399d0de83ece47c2bfa672005b3de0e66eb86e8d779481d054244943da4",
        "wave_spec": "acb5609e5ccfdecbfa27b3174ec05b8443e19a963b26841381f85160b97a0337",
    },
    "manifest": "41b85531730600bbe044cecec440865d6878af261f725bc65ed73ab4b0612728",
    "w8": "5074f9a44a36559bf4257f1b95344a076abfd1701490be53f6c976f00256eeb2",
    "w9": "5f2173bb9f642ff26c393a0ed1771852c1fec0581d11a7de71b9d2df37c84960",
    "v9": "deeec38feb0c6b6772f6cc369a795af07df940730e45478661c41626710d1642",
    "slots": {"head": 228, "extension": 340, "top5": 568},
    "counts": {
        "common": 11307,
        "roster": 11333,
        "both_missing": 12,
        "t_only": 14,
        "d_only": 0,
        "all_five": 11307,
    },
    "overlap": {"head": 71, "extension": 63, "top5": 233},
}
ARMS = ("D", "T", "M")
TIERS = ("head", "extension", "top5")
PAIRS = ("T-D", "M-D", "T-M")
UNIT = 10_000_000


def select(values):
    for scores in values.values():
        for arm in ("D", "T"):
            x = scores[arm]
            check(x is None or type(x) in (int, float) and math.isfinite(x), "score")
    pool = sorted(k for k, v in values.items() if v["D"] is not None and v["T"] is not None)
    check(pool, "no comparable scores")
    h, t = (2 * len(pool) + 99) // 100, (5 * len(pool) + 99) // 100
    result = {"pool": pool}
    orders = {a: sorted(pool, key=lambda k: -values[k][a]) for a in ("D", "T")}
    head = orders["D"][:h]
    exclude = set(head)
    orders["M"] = head + [k for k in orders["T"] if k not in exclude]
    for a, ranked in orders.items():
        check(len(ranked) == len(pool) == len(set(ranked)), "duplicate")
        result[a] = {"head": ranked[:h], "extension": ranked[h:t], "top5": ranked[:t]}
    return result


def inputs(day):
    check(day in c.PINS, "day")
    return SimpleNamespace(
        day=day,
        roster=c.ROSTERS / (day + ".json"),
        roster_sha256=c.PINS[day][0],
        input=c.PROBES,
        summary_sha256=c.PINS[day][1],
        exec_git=c.EXEC,
        synthetic=False,
    )


def day_plan(day, doc, proof, source, codes):
    check(
        day in c.PINS
        and doc["date"] == day
        and doc["decision_ns"] == c.D
        and doc["roster_sha256"] == proof["roster_sha256"] == c.PINS[day][0]
        and doc["sources"] == source
        and doc["research_only"] is True
        and doc["trading_eligible"] is False
        and doc["arms"] == list(s.ARMS),
        "identity",
    )
    rows = doc["rows"]
    valid = m.valid_codes(day, [k for k in codes if k.startswith(("00", "30"))])
    check([r["code"] for r in rows] == sorted(valid) and len(rows) == proof["rows"], "eligible roster")
    values = {}
    for r in rows:
        check(
            r["board"] == r["code"][:2]
            and r["ready_ns"] == dict.fromkeys(s.ARMS)
            and set(r["scores"]) == set(s.ARMS),
            "clock or arm",
        )
        values[r["code"]] = r["scores"]
    result = {}
    for b in c.BOARDS:
        subset = {k: v for k, v in values.items() if k.startswith(b)}
        plan = select(subset)
        signed = proof["boards"][b]
        by_arm = {a: {k: row[a] for k, row in subset.items()} for a in s.ARMS}
        check(
            s.board_report(by_arm, set(subset)) == signed
            and digest(plan["pool"]) == signed["common_sha256"],
            "score coverage",
        )
        for arm in ("D", "T"):
            for tier in TIERS:
                check(digest(plan[arm][tier]) == signed["paired"][arm][tier + "_sha256"], "rank drift")
        result[b] = plan
    return result


def read_receipt(root, name, pin):
    file = root / name
    check(file.resolve() == file and file.stat().st_size < 2**21, "receipt path")
    data = file.read_bytes()
    check(s.gate.sha(data) == pin, "receipt hash")
    return json.loads(data, object_pairs_hook=p._unique)


def plans():
    signed = read_receipt(s.ROOT, "model-w9-receipt.json", PINS["v9"])
    folder = s.ROOT / "output"
    check(folder.resolve() == folder, "score path")
    proof = p._pinned(folder / "summary.json", PINS["w9"], sealed=False)
    check(
        proof == signed["summary"]
        and proof["contract_sha256"] == s.CONTRACT == PINS["proof"]["score-contract-v1"]
        and set(proof["days"]) == set(c.PINS)
        and signed["verified"]["totals"] == PINS["counts"],
        "source proof",
    )
    jobs = {}
    for day in c.PINS:
        ref = proof["days"][day]
        doc = p._pinned(folder / (day + ".json"), ref["sha256"], sealed=False)
        jobs[day] = day_plan(day, doc, ref, proof["sources"], c.roster(inputs(day)))
    grids = [g for d in jobs.values() for g in d.values()]
    check(sum(len(g["pool"]) for g in grids) == PINS["counts"]["common"], "common pool")
    for tier in TIERS:
        check(
            all(sum(len(g[a][tier]) for g in grids) == PINS["slots"][tier] for a in ARMS)
            and sum(len(set(g["D"][tier]) & set(g["T"][tier])) for g in grids) == PINS["overlap"][tier],
            "slot totals",
        )
    return jobs


def settlements():
    signed = read_receipt(m.ROOT, "model-w8-receipt.json", PINS["w8"])
    summary = signed["summary"]
    check(
        signed["handoff_sha256"] == PINS["proof"]["model-w8-handoff"]
        and summary["reference_sha256"] == PINS["manifest"]
        and summary["direction"] == "XSHE buy"
        and summary["decision_ns"] == c.D
        and summary["exit_ns"] == c.costs.EXIT
        and summary["execution_revision"] == c.EXEC
        and summary["factor_revision"] == c.FACTOR
        and not summary["trading_eligible"]
        and c.PROBES.resolve() == c.PROBES,
        "fixed execution",
    )
    closes = m.load_closes(m.ROOT / "anchors/raw/reference", PINS["manifest"])
    result = {}
    for day in c.PINS:
        prices, _, meta = closes[day]
        check(meta == summary["days"][day]["close_receipt"], "close proof")
        result[day] = (c.read_trades(inputs(day)), prices)
    return result


FIELDS = [
    "requests",
    "opened",
    "not_opened",
    "pending",
    "closed",
    "entry_requested",
    "entry_shares",
    "exit_shares",
    "pending_shares",
    "entry_cash_cents",
    "exit_cash_cents",
    "matched_entry_cents",
    "pending_entry_cents",
    "entry_fee_1e7",
    "exit_fee_1e7",
    "known_mark_cents",
    "unpriced_shares",
    "unpriced_requests",
    "unpriced_entry_cents",
    "realized_net_1e7",
    "unrealized_net_1e7",
    "net_1e7",
    "closed_entry_cents",
    "closed_exit_cents",
    "closed_fees_1e7",
    "closed_net_1e7",
]


def difference(a, b):
    return None if a is None or b is None else a - b


def yuan(x):
    return None if x is None else x / UNIT


def total(items):
    values = list(items)
    return None if None in values else sum(values)


def metrics(row):
    net = row["net_1e7"]
    cash = row["entry_cash_cents"]
    tick = row["entry_shares"] + row["exit_shares"]
    check(
        row["entry_shares"] == row["exit_shares"] + row["pending_shares"]
        and row["requests"] == row["not_opened"] + row["pending"] + row["closed"]
        and row["entry_fee_1e7"] == cash * 9
        and row["exit_fee_1e7"] == row["exit_cash_cents"] * 59
        and (net is None) == bool(row["unpriced_shares"]),
        "cash and shares",
    )
    if net is not None:
        check(
            net
            == (row["exit_cash_cents"] + row["known_mark_cents"] - cash) * m.CENT
            - row["entry_fee_1e7"]
            - row["exit_fee_1e7"],
            "net",
        )
    return dict(
        **row,
        net_yuan=yuan(net),
        net_bp=m.ratio(net, cash * 10),
        yuan_per_request=m.ratio(yuan(net), row["requests"]),
        tick_cost_cents=tick,
        tick_net_yuan=yuan(difference(net, tick * m.CENT)),
        closed_net_yuan=yuan(row["closed_net_1e7"]),
        conditional_bp=m.ratio(row["closed_net_1e7"], row["closed_entry_cents"] * 10),
    )


def benchmark(r, pool):
    for name, field in (("above_pool_yuan", "entry_cash_cents"), ("above_equal_requests_yuan", "requests")):
        base = m.ratio(pool["net_1e7"], pool[field])
        r[name] = yuan(difference(r["net_1e7"], None if base is None else base * r[field]))
    return r


def compare(a, b, added, removed):
    delta = difference(a["net_1e7"], b["net_1e7"])
    for key in (
        "requests",
        "closed_net_1e7",
        "realized_net_1e7",
        "entry_cash_cents",
        "entry_fee_1e7",
        "exit_fee_1e7",
    ):
        check(a[key] - b[key] == added[key] - removed[key], "substitution")
    if delta is not None:
        check(delta == added["net_1e7"] - removed["net_1e7"], "difference")
    return {
        "delta_1e7": delta,
        "delta_yuan": yuan(delta),
        "tick_delta_yuan": yuan(difference(delta, (a["tick_cost_cents"] - b["tick_cost_cents"]) * m.CENT)),
        "closed_delta_yuan": yuan(a["closed_net_1e7"] - b["closed_net_1e7"]),
        "in": added,
        "out": removed,
    }


def reconcile(results):
    groups = results["groups"]
    for a in ARMS:
        for field in FIELDS:
            check(
                total(groups[a][tier][field] for tier in ("head", "extension")) == groups[a]["top5"][field],
                "tiers",
            )
    check(groups["D"]["head"] == groups["M"]["head"], "locked head")
    for tier in TIERS:
        diff = results["diff"]
        if all(diff[pair][tier]["delta_1e7"] is not None for pair in PAIRS):
            check(
                diff["T-D"][tier]["delta_1e7"]
                == diff["M-D"][tier]["delta_1e7"] + diff["T-M"][tier]["delta_1e7"],
                "bridge",
            )
    return results


def settle(plan, trades, prices):
    def measure(ids):
        marked = m.mark({k: trades[k] for k in ids}, prices)
        return metrics({field: marked[field] for field in FIELDS})

    pool = measure(plan["pool"])
    groups = {a: {tier: benchmark(measure(plan[a][tier]), pool) for tier in TIERS} for a in ARMS}
    diffs = {}
    for pair in PAIRS:
        a, b = pair.split("-")
        diffs[pair] = {}
        for tier in TIERS:
            x, y = set(plan[a][tier]), set(plan[b][tier])
            diffs[pair][tier] = compare(groups[a][tier], groups[b][tier], measure(x - y), measure(y - x))
    return reconcile({"pool": pool, "groups": groups, "diff": diffs})


def combine(cells):
    def merge(rows):
        return metrics({k: total(r[k] for r in rows) for k in FIELDS})

    pool = merge([x["pool"] for x in cells])
    groups = {a: {} for a in ARMS}
    diffs = {pair: {} for pair in PAIRS}
    for tier in TIERS:
        for a in ARMS:
            rows = [x["groups"][a][tier] for x in cells]
            g = groups[a][tier] = merge(rows)
            for k in ("above_pool_yuan", "above_equal_requests_yuan"):
                g[k] = total(r[k] for r in rows)
        for pair in PAIRS:
            a, b = pair.split("-")
            diffs[pair][tier] = compare(
                groups[a][tier],
                groups[b][tier],
                *(merge([x["diff"][pair][tier][k] for x in cells]) for k in ("in", "out")),
            )
    return reconcile({"pool": pool, "groups": groups, "diff": diffs})


def run():
    check(ROOT.resolve() == ROOT, "root")
    jobs = plans()
    lock = ROOT / "locked.json"
    seal = s.publish(lock, {"score_sha256": PINS["w9"], "days": jobs})
    check(p._pinned(lock, seal, sealed=False)["days"] == jobs, "lock")
    trades = settlements()
    cells = {}
    for day in c.PINS:
        cells[day] = {b: settle(plan, *trades[day]) for b, plan in jobs[day].items()}
    days = list(c.PINS)
    parts = {"first_three": days[:3], "last": days[3:], "all": days}
    periods = {
        name: combine([cells[d][b] for d in dates for b in c.BOARDS]) for name, dates in parts.items()
    }
    check(file_sha256(lock) == seal, "lock changed")
    summary = {
        "locked_sha256": seal,
        "pins": PINS,
        "days": cells,
        "periods": periods,
        "research_only": True,
        "trading_eligible": False,
        "account_replay": False,
        "scope": "XSHE fixed 100-share requests, buy 09:35:05, attempt sell 11:20, signed raw closes",
        "stress": "one cent per executed share on each leg, fees and quantities fixed",
        "benchmark": "sum of within-day board differences vs pool at group actual opening cash and request count",
    }
    print(s.publish(ROOT / "summary.json", summary), flush=True)


if __name__ == "__main__":
    run()
