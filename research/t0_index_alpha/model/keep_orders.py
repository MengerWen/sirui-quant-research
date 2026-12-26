"""Prior-only nominal orders. The host adapter never opens an outcome file."""

import argparse
import json
import math
import re
from pathlib import Path

from . import lag_host as host
from .frozen_rank import fingerprint, require

inv = host.inv
cb = host.cb
TRIAL = json.loads((cb.HERE / "keep_trial.json").read_bytes())


def totals(books, board="all"):
    return {
        name: None
        if money is None
        else [
            len(inv.subset(money, board)),
            math.fsum(inv.subset(money, board).values()),
        ]
        for name, money in books.items()
    }


def compose(gross, cap, budget, record):
    """Reconstruct frozen partitions. A whole-day gap has no observed C."""
    require(budget in inv.CASH, "budget")

    def check(money):
        require(
            all(
                re.fullmatch(r"(00|30)[0-9]{4}", c)
                and c in cap
                and 0 < amt <= cap[c] <= inv.x.AMOUNT
                for c, amt in money.items()
            ),
            "cap",
        )
        require(math.fsum(money.values()) * (1 + inv.w.BUY) <= budget + inv.EPS, "cash")

    check(gross)
    if record is None:
        return {"A": dict(gross), "B": gross, "C": None}
    require(record["gross"] == gross, "gross")
    missing = record["missing"]
    require(
        len(set(missing)) == len(missing) and set(missing) <= gross.keys(),
        "reserved keys",
    )
    held = {c: gross[c] for c in missing}
    base = {c: v for c, v in gross.items() if c not in held}
    old, new = record["paired"] or ({}, {})
    require(old.keys() == base.keys() and held.keys().isdisjoint(new), "overlap")
    require(
        sorted(new.keys() - old.keys()) == record["added"]
        and sorted(old.keys() - new.keys()) == record["displaced"],
        "rotation",
    )
    for board in inv.f.BOARDS:
        sizes = [len(inv.subset(m, board)) for m in (gross, held, old, new)]
        ref = record["board"][board]
        require(
            sizes
            == [
                ref["slots"],
                ref["missing_head"],
                ref["known_slots"],
                ref["known_slots"],
            ],
            "board seats",
        )
    check(new)
    expected = host.lc.net_rank.paired(
        base, inv.allocate(list(new), cap, budget)["money"]
    )
    for actual, target in zip((old, new), expected or ({}, {}), strict=True):
        require(actual.keys() == target.keys(), "pair")
        for c, value in actual.items():
            cb.agree(value, target[c])
    kept = {**held, **new}
    check(kept)
    require(
        len(kept) == len(gross)
        and math.fsum(kept.values()) <= math.fsum(gross.values()) + inv.EPS,
        "recycling",
    )
    return {"A": kept, "B": gross, "C": new}


def from_intent(day, row, plan, intent):
    require(
        day == plan["date"]
        and row["prior"] == plan["prior"]
        and row["today"]
        and row["has_weight"],
        "day",
    )
    if row["lag"]:
        require(
            intent is not None
            and (intent["date"], intent["prior"]) == (day, row["prior"])
            and intent["version"] == host.lc.VERSION
            and intent["tradable"] is False
            and fingerprint(intent["orders"]) == intent["orders_sha256"],
            "intent",
        )
    else:
        require(intent is None, "gap")
    results = {}
    for scope in inv.e.SCOPES:
        for arm in inv.f.NEW:
            book = plan["arms"][scope + "/" + arm]
            for budget in inv.CASH:
                for method in TRIAL["methods"]:
                    key = f"{scope}/{budget}/{arm}/{method}"
                    leg = book["budgets"][str(budget)][method]
                    cb.agree(
                        math.fsum(leg["money"].values()) * (1 + inv.w.BUY)
                        + leg["idle"],
                        budget,
                    )
                    results[key] = compose(
                        leg["money"],
                        plan["cap"],
                        budget,
                        None if intent is None else intent["orders"][key],
                    )
    require(
        len(results) == 48
        and (intent is None or results.keys() == intent["orders"].keys()),
        "axis",
    )
    return results


def read_day(day, source, plans, reg, full_pin):
    cal = host.lc.calendar(reg["calendar"], set(reg["days"]))
    require(day in reg["days"], "date")
    pin = reg["calendar"][day]["plan_sha256"]
    plan = inv.oof._load(plans / "plans" / (day + ".json"), pin)["data"]
    intent = host.read_orders(source, full_pin, day)
    return from_intent(day, cal[day], plan, intent)


def check_deps(reg):
    pins = reg["script_sha256"]
    require(
        host.local.shared_pins() == reg["shared_sha256"]
        and host.local.code_pins(pins) == pins,
        "source pins",
    )
    require(
        reg["lock"] == host.lc.net_rank.W29_LOCK
        and reg["gate"] == TRIAL["gate"]
        and list(inv.CASH) == TRIAL["budgets"]
        and inv.w.BUY == reg["params"]["buy"],
        "params",
    )


def read_day_orders(day):
    """Authorized original host only. Return internal maps, never print them."""
    root = Path("/tmp/wangly-t0ia-model-w32")
    reg = inv.oof._load(root / "bundle.json", TRIAL["bundle"])["registration"]
    check_deps(reg)
    return read_day(day, root, inv.ROOT / "output", reg, TRIAL["intent"])


def verify_totals(data, daily):
    """After freezing only. Compare the anonymous receipt without releasing any key."""
    require(data.keys() == daily["items"].keys(), "daily groups")
    for key, maps in data.items():
        for board in host.lc.BOARDS:
            cell = daily["items"][key][board]
            count, holes = cell["counts"][:2]
            for name, total in totals(maps, board).items():
                book = cell["books"][name]
                require((book is None) == (total is None), "absence")
                if total is not None:
                    require(
                        total[0] == (count - holes if name == "C" else count), "count"
                    )
                    cb.agree(total[1], book[0])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("day")
    parser.add_argument("--daily", type=Path)
    parser.add_argument("--pin")
    args = parser.parse_args()
    day = args.day
    try:
        data = read_day_orders(day)
        require(bool(args.daily) == bool(args.pin), "pin")
        if args.daily:
            daily = inv.oof._load(args.daily, args.pin)
            require(daily["day"] == day, "day")
            verify_totals(data, daily)
        print(
            json.dumps(
                {
                    "daily_verified": bool(args.daily),
                    "groups": len(data),
                    "sha256": fingerprint(data),
                    "allocation_sha256": fingerprint(
                        {
                            k: {board: totals(v, board) for board in host.lc.BOARDS}
                            for k, v in data.items()
                        }
                    ),
                    "tradable": False,
                }
            )
        )
    except (
        OSError,
        ValueError,
        ArithmeticError,
        LookupError,
        TypeError,
        AttributeError,
    ):
        raise SystemExit("order check blocked") from None


if __name__ == "__main__":
    main()
