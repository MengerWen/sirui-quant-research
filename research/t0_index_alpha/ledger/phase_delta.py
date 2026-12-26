"""Independent-day signed close coefficients. No quote access or fill simulation."""

from itertools import combinations

ARMS = ("T", "D", "B")
MODES = ("original", "D", "D1", "D2")


def require(ok):
    if not ok:
        raise ValueError("phase contract")


def component(day, position, cash):
    """An unknown entry has no quantity here. An unknown sale has a maximum quantity."""
    h, u, k = (position[x] for x in ("holdings", "unknown", "known"))
    require(type(cash) is int)
    require(all(type(n) is int and n > 0 for n in h.values()))
    require(
        all(
            (c not in h and n is None) or (c in h and type(n) is int and n == h[c] // 100 * 100)
            for c, n in u.items()
        )
    )
    require(k == {c: n - u.get(c, 0) for c, n in h.items() if n > u.get(c, 0)})
    return {"day": day, "cash": cash, "holdings": h, "unknown": u, "known": k}


def net(a, b):
    return {c: n for c in sorted(a.keys() | b.keys()) if (n := a.get(c, 0) - b.get(c, 0))}


def compare(a, b):
    require(a["day"] == b["day"])
    left, right = a["holdings"], b["holdings"]
    delta = net(left, right)
    fixed = net(a["known"], b["known"])
    unknown = a["unknown"].keys() | b["unknown"].keys()
    uncertain = net(
        {c: q for c, q in a["unknown"].items() if q}, {c: q for c, q in b["unknown"].items() if q}
    )
    require(net(delta, uncertain) == fixed)
    cash = a["cash"] - b["cash"]
    common = sum(min(n, right.get(c, 0)) for c, n in left.items())
    gross = sum(map(abs, delta.values()))
    require(2 * common + gross == sum(left.values()) + sum(right.values()))
    shares = sum(delta.values())
    holes = unknown | delta.keys()
    # Coefficients can have opposite signs. Only a single nonzero term
    # determines one security's break-even price.
    private = {
        "conditional": delta,
        "fixed": fixed,
        "cash_1e7": cash,
        "unknown_left": a["unknown"],
        "unknown_right": b["unknown"],
        "single_price_yuan": -cash / (10**7 * shares) if len(delta) == 1 and not unknown else None,
    }
    public = {
        "cash_1e7": cash,
        "common_shares": common,
        "fixed_common_shares": sum(min(n, b["known"].get(c, 0)) for c, n in a["known"].items()),
        "difference_keys": len(delta),
        "absolute_shares": gross,
        "signed_shares": shares,
        "fixed_keys": len(fixed),
        "fixed_absolute_shares": sum(map(abs, fixed.values())),
        "unknown_keys": len(unknown),
        "zero_delta_unknown_keys": len(unknown - delta.keys()),
        "required_value_gap_1e7": -cash if delta else None,
        "identified_net_1e7": cash if not holes else None,
    }
    for name, side in [("left", a), ("right", b)]:
        public[name + "_unknown_entry_keys"] = sum(n is None for n in side["unknown"].values())
        public[name + "_unknown_exit_shares"] = sum(n or 0 for n in side["unknown"].values())
    return private, public


def reconcile(day, marks):
    """Verify W24 private coefficients and reduce all 30 within-day comparisons."""
    states = {}
    public = {}
    private = {}
    cross_arm = set()
    cross_time = set()
    for m in MODES:
        rec = marks["modes"][m]
        states[m] = {arm: component(day, rec["arms"][arm], rec["cash_1e7"][arm]) for arm in ARMS}
    for m in MODES:
        for a, b in combinations(ARMS, 2):
            label = f"{m}/{a}-{b}"
            private[label], public[label] = compare(states[m][a], states[m][b])
            cross_arm.update(private[label]["conditional"])
            require(private[label]["conditional"] == marks["modes"][m]["coefficients"][a + "-" + b])
    for early, late in combinations(MODES, 2):
        for arm in ARMS:
            label = f"{arm}/{late}-{early}"
            private[label], public[label] = compare(states[late][arm], states[early][arm])
            cross_time.update(private[label]["conditional"])
            original = marks["time_differences"][early + "_to_" + late][arm]
            require(
                private[label]["conditional"] == original["coefficients"]
                and private[label]["cash_1e7"] == original["cash_1e7"]
            )
    lists = {}
    for name, field in (("full", "holdings"), ("fixed", "known"), ("unknown", "unknown")):
        lists[name] = sorted(set().union(*(v[field] for arms in states.values() for v in arms.values())))
    lists["cross_time"] = sorted(cross_time)
    lists["cross_arm"] = sorted(cross_arm)
    lists["difference"] = sorted(set(lists["cross_time"]) | set(lists["cross_arm"]))
    lists["resolved_difference"] = sorted(
        set().union(
            *(
                v["conditional"].keys() - v["unknown_left"].keys() - v["unknown_right"].keys()
                for v in private.values()
            )
        )
    )
    lists["possible_after_reports"] = sorted(set(lists["difference"]) | set(lists["unknown"]))
    lists["possible_full"] = sorted(set(lists["full"]) | set(lists["unknown"]))
    lists["extra_time_difference"] = sorted(cross_time - cross_arm)
    lists["common_all"] = sorted(set(lists["full"]) - set(lists["possible_after_reports"]))
    lists["additional_full"] = sorted(set(lists["full"]) - set(marks["modes"]["original"]["full"]))
    return {"date": day, "comparisons": private, "keys": lists, "states": states}, {
        "counts": {k: len(v) for k, v in lists.items()},
        "pairs": public,
        "identified_time": sum(
            public[f"{arm}/{late}-{early}"]["identified_net_1e7"] is not None
            for early, late in combinations(MODES, 2)
            for arm in ARMS
        ),
        "identified": sum(x["identified_net_1e7"] is not None for x in public.values()),
    }
