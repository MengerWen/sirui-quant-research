"""Source-to-application count reconciliation and anonymous daily reductions."""

from collections import Counter, defaultdict

from research.t0_index_alpha.ledger import run

from ..reconcile import require
from ..relay_days import demand, sealed
from .pressure import PHASES, SIDES, prepare, pressure, split


def bundle_flow(market, bundle):
    folded = Counter()
    counts = defaultdict(Counter)
    signs = Counter()
    tasks = Counter()
    for fold in bundle["signals_by_fold_start"].values():
        require(fold["total"] == fold["buy"] + fold["sell"], "emitted total")
        for side in SIDES:
            folded[side] += int(fold[side])
            tasks[side + "_empty_folds"] += int(not fold[side])
    for a in bundle["w4_fold_audits"]:
        side = a["side"]
        require(side in SIDES, "task direction")
        tasks[side + "_tasks"] += 1
        tasks[side + "_skipped"] += int(bool(a.get("skipped")))
    for r in bundle["w4_sigs"]:
        side = r.side
        require(side in SIDES, "record direction")
        signs[side] += 1
        c = counts[f"{demand.window(int(r.decision_at_ns))}/{market.upper()}/{side}"]
        c["all"] += 1
        c["index" if r.pool_slice == "CSI2000" else "other"] += 1
    require(signs == folded, "fold directions")
    return {
        "emitted": signs,
        "by_segment": counts,
        "tasks": tasks,
        "folds": len(bundle["signals_by_fold_start"]),
        "pre_filter_denominator": None,
    }


def analyze(day, ideas, tables, original):
    require(
        run.digest(demand.reduce_day(day, ideas, tables)) == run.digest(original),
        "original reconciliation",
    )
    firsts, flow = split(ideas)
    result = {}
    for name, table in tables.items():
        old, orders, eligibility = prepare(day, firsts, table)
        require(
            all(v["first"] == flow[k]["first"] for k, v in eligibility.items())
            and sum(v["first"] for v in eligibility.values()) == sum(map(len, firsts)),
            "first count",
        )
        result[name] = {
            "coverage": eligibility,
            "phases": pressure(old, orders) if table is not None else None,
        }
    return {"signals": flow, "outside": original["outside"], "sources": result}


def add(dst, src):
    for k, v in src.items():
        if isinstance(v, dict):
            add(dst.setdefault(k, {}), v)
        else:
            dst[k] = dst.get(k, 0) + v


def classify(p):
    arms = p["arms"]
    common = arms["isolate"]["prefix"]
    a = arms["release"]["applications"]
    delta = p["comparisons"]["release_minus_isolate"]
    cash = common.get("isolated", 0)
    tags = ["covered"]
    if not a.get("proposed"):
        tags.append("zero_proposal")
    if a.get("requests") and cash:
        tags.append("positive_receipts_with_requests")
        if delta.get("added", 0) > 0:
            tags.append("extra")
        else:
            tags.append("no_extra")
            if a.get("same_name_loss_buy", 0) + a.get("same_name_loss_sell", 0):
                tags.append("inventory_block")
            if not a.get("cash_loss_buy", 0) + a.get("cash_loss_sell", 0) and a.get(
                "proposed", 0
            ):
                tags.append("cash_slack")
    if delta.get("displaced", 0):
        tags.append("displacement")
    return tags


def summarize(days, bundles=None):
    counters = {}
    sources = {}
    for day, item in days.items():
        add(counters, item["signals"])
        for name, part in item["sources"].items():
            g = sources.setdefault(
                name,
                {
                    "coverage": {},
                    "known": 0,
                    "missing": 0,
                    "phases": {},
                    "strata": {},
                    "examples": {},
                },
            )
            add(g["coverage"], part["coverage"])
            if part["phases"] is None:
                g["missing"] += 1
                continue
            g["known"] += 1
            add(g["phases"], part["phases"])
            for segment, p in part["phases"].items():
                for tag in classify(p):
                    g["strata"].setdefault(segment, Counter())[tag] += 1
                    if tag not in (
                        "extra",
                        "displacement",
                        "inventory_block",
                        "cash_slack",
                    ):
                        continue
                    diff = p["comparisons"]["release_minus_isolate"]
                    rank = (
                        diff["added"]
                        if tag == "extra"
                        else diff["displaced"]
                        if tag == "displacement"
                        else p["arms"]["isolate"]["prefix"]["isolated"]
                    )
                    examples = g["examples"].setdefault(segment + "/" + tag, [])
                    examples.append([rank, day])
                    examples.sort(reverse=True)
                    del examples[3:]
    for g in sources.values():
        require(g["known"] + g["missing"] == len(days), "missing calendar")
        for k, c in counters.items():
            require(
                c.get("first", 0) == g["coverage"].get(k, {}).get("first", 0),
                "first aggregate",
            )
    if bundles is not None:
        raw = {k: v["raw"] for k, v in counters.items()}
        require(
            raw
            == {
                k: v["index"]
                for b in bundles.values()
                for k, v in b["by_segment"].items()
                if v.get("index") and not k.startswith("outside/")
            },
            "sealed population",
        )
        require(sources["range"]["known"] == 104, "main coverage")
    focus = (
        days[sealed.FOCUS]["sources"]["sdk"]["phases"] if sealed.FOCUS in days else None
    )
    return {
        "dates": len(days),
        "signals": counters,
        "sources": sources,
        "sdk_focus": focus,
        "outside": sum(x["outside"] for x in days.values()),
        "segments": list(PHASES),
    }
