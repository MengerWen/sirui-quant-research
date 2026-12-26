"""Read W19 attribution only after sealing all four daily replays."""

from collections import Counter
from itertools import product
from math import isclose

from .phase_run import commit
from .relay_evidence import checked
from .seal import fingerprint, require
from .tail_book import HORIZONS, MODES, audit
from .tail_gateway import DAYS, PINS, PROTOCOL, S
from .tail_manifest import ROOT as JOIN
from .tail_manifest import signed

LABELS = ("no_quote", "outside", "no_sweep", "sweep_out", "within")
DIMS = tuple(
    (*mb, s, p)
    for mb, s, p in product(
        (("XSHG", "main"), ("XSHG", "star"), ("XSHE", "main"), ("XSHE", "chinext")),
        ("buy", "sell"),
        ("am", "pm"),
    )
)


def proxy(day, gate):
    first, post = gate["chain"][day]
    require(first == PINS[day], "join")
    doc = checked(JOIN.parent / "daily" / (day + ".json"), post)
    b = doc["body"]
    pins = b["pins"]
    require(
        fingerprint(b) == doc["sha256"]
        and pins["join"] == first
        and pins["day"] == day
        and pins["protocol"] == PROTOCOL,
        "post",
    )
    src = signed(day)
    sellers = [
        (i, o) for i, o in enumerate(src["orders"]) if o["pre"]["side"] == "sell"
    ]
    labels = {}
    for (i, o), r in zip(sellers, b["result"]["rows"], strict=True):
        p = o["pre"]
        require(
            0 <= r[0] < len(DIMS)
            and DIMS[r[0]]
            == (p["market"], p["board"], "sell", "am" if p["ns"] < 46800 * S else "pm")
            and 0 <= r[1] < len(gate["slots"])
            and gate["slots"][r[1]][:3] == [p["ns"], *o["ends"]]
            and r[8] == o["arms"]
            and 0 <= r[2] < len(LABELS),
            "position",
        )
        if o["arms"][0][0]:
            labels[i] = LABELS[r[2]]
    return labels


def classify(row):
    t = Counter(row["values"])
    audit(t)
    require(
        t["open_unfilled"] == t["open_depth_loss"] + t["open_limit_loss"]
        and t["known_pending"]
        == t["rounding"] + t["close_depth_loss"] + t["close_limit_loss"],
        "shares",
    )
    flag = (
        "open_missing"
        if t["open_unknown"]
        else "not_opened"
        if not t["opened"]
        else "exit_missing"
        if t["exit_unknown"]
        else "not_closed"
        if not t["closed"]
        else "full_pair"
        if t["closed"] == t["requested"]
        else "partial_pair"
    )
    t["count_" + flag] += 1
    t["any_pair"] += int(bool(t["closed"]))
    t["any_open"] += int(bool(t["opened"]))
    for leg, k in (("entry", 59), ("exit", 9)):
        hit = row[leg]
        if hit and hit["filled"] is not None:
            require(hit["gross_fen"] * k == hit["fee_1e7"], "cost")
            if "r" in hit:
                require(hit["ack"] == hit["r"] + 50_000_000, "ack")
    return t


def compare(x, y):
    z = Counter(orders=1)
    known = not any(t["open_unknown"] or t["exit_unknown"] for t in (x, y))
    both = min(x["closed"], y["closed"])
    z["common_qty"] = both
    z["common_orders"] = int(both > 0)
    z["unresolved_orders"] = int(not known)
    z["jointly_observed_orders"] = int(known)
    for name, t in zip(MODES, (x, y), strict=True):
        n = t["closed"]
        z[name + "_closed"] = n
        common = t["matched_yuan"] * both / n if n else 0
        z[name + "_common_yuan"] = common
        group = name + ("_extra" if known else "_opposite_missing")
        z[group + "_qty"] = n - both
        z[group + "_yuan"] = t["matched_yuan"] - common
        require(known or not both, "unknown")
    z["common_strict_minus_base_yuan"] = z["strict_common_yuan"] - z["base_common_yuan"]
    return z


def slices(orders, rows, labels, pilot):
    by = {(r["idx"], r["mode"], r["horizon"]): r for r in rows}
    require(
        len(by) == len(rows) == 4 * len(orders)
        and set(labels) == {o["idx"] for o in orders},
        "coverage",
    )
    out = {}
    for o in orders:
        i = o["idx"]
        session = o["market"] + ("_am" if o["ns"] < 43200 * S else "_pm")
        cohort = "pilot" if i in pilot else "added"
        label = labels[i]
        groups = ("all", session, cohort, label, session + "/" + cohort + "/" + label)
        for h in HORIZONS:
            x, y = [classify(by[i, m, h]) for m in MODES]
            for prefix, t in (("base", x), ("strict", y), ("pair", compare(x, y))):
                table = out.setdefault(prefix + "_" + h, {})
                for g in groups:
                    table.setdefault(g, Counter()).update(t)
    return out


def summarize(pin, seals, totals, timing, verify):
    from .primary_run import GATE, OLD, ROOT, old_day

    plan = checked(ROOT / "plan.json", pin)
    gate = checked(JOIN.parent / "gate.json", GATE)
    require(
        gate["days"] == list(DAYS)
        and gate["protocol"] == PROTOCOL
        and gate["intents"] == 273,
        "pilot",
    )
    by_day = {}
    stats = {}
    for day, stamp in zip(DAYS, seals, strict=True):
        folder = ROOT / day
        z = checked(folder / "daily.json", stamp)
        spec = checked(ROOT / (day + ".orders.json"), z["orders"])
        rows = checked(folder / "receipts.json", z["receipts"])["rows"]
        old, orig, _ = old_day(day)
        pilot = {o["idx"] for o in orig["orders"]}
        require(
            [r for r in rows if r["idx"] in pilot]
            == checked(OLD / day / "receipts.json", old["receipts"])["rows"],
            "pilot parity",
        )
        labels = proxy(day, gate)
        attribution = commit(
            folder / "attribution.json",
            {
                "daily": stamp,
                "gate": GATE,
                "labels": {str(i): v for i, v in labels.items()},
            },
            verify,
        )
        groups = slices(spec["orders"], rows, labels, pilot)
        for k, table in groups.items():
            for g, t in table.items():
                stats.setdefault(k, {}).setdefault(g, Counter()).update(t)
            if not k.startswith("pair"):
                for field, value in z["results"][k]["all"].items():
                    require(
                        isclose(value, table["all"][field], rel_tol=0, abs_tol=1e-6),
                        "daily",
                    )
        by_day[day] = {
            "daily": stamp,
            "attribution": attribution,
            "orders": z["orders"],
            "limits": z["limits"],
            "receipts": z["receipts"],
            "archive": z["archive"],
            "frames": z["frames"],
            "pages": z["pages"],
            "market": z["market"],
            "clocks": z["clocks"],
            "results": {
                k: {g: t for g, t in table.items() if "/" not in g}
                for k, table in groups.items()
            },
        }
    for k, table in stats.items():
        require(
            table["all"]["orders"] == plan["counts"]["orders"]
            and table["pilot"]["orders"] == 25,
            "denominator",
        )
        if not k.startswith("pair"):
            for t in table.values():
                audit(t)
    return commit(
        ROOT / "summary.json",
        {
            "plan": pin,
            "gate": GATE,
            "days": by_day,
            "totals": stats,
            "pages": totals,
            "counts": plan["counts"],
            "resources": timing,
            "reentry_queries": 0,
            "trading_eligible": False,
            "account_net": None,
            "terminal": None,
            "formal_days": 0,
        },
        verify,
    )
