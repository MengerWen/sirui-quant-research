"""Pre-decision reserve allocation. No outcome input to any allocation function."""

from itertools import product
from types import SimpleNamespace

from . import intent_slices as prev
from .grid_run import check, rule

BUDGETS = (300_000_000, 255_000_000)
ARMS = tuple(product(("q", "requested"), ("both", "sell"), BUDGETS, ("credit", "full")))
REASONS = (
    "outside_direction",
    "missing_upper",
    "zero_order",
    "original_zero",
    "cash_lot",
    "partial",
    "full",
)
FIELDS = ("q", "used_fen", "cover_fen", "open_fee_fen", "gross_fen", "reason")


def allowed(p, limit, direction):
    if direction == "sell" and p["side"] != "sell":
        return 0, "outside_direction"
    if p["unpriced"]:
        return 0, "missing_upper"
    if not p["requested"]:
        return 0, "zero_order"
    if not p[limit]:
        return 0, "original_zero"
    return p[limit], None


def cost(p, q, policy):
    values = rule.cash(p, q)
    cover = values["sell_cover_fen"]
    used = (
        cover if policy == "full" and p["side"] == "sell" else values["cash_need_fen"]
    )
    return used, cover, values["open_fee_fen"], values["gross_fen"]


def order(p, limit, direction, policy, free):
    top, reason = allowed(p, limit, direction)
    if not top:
        return [0, 0, 0, 0, 0, REASONS.index(reason)]
    stock = p["market"], p["code"]
    buy = p["side"] == "buy"
    if policy == "credit" and not buy:
        req = SimpleNamespace(
            stock=stock, side=p["side"], limit_fen=p["bid"], upper_fen=p["upper"]
        )
        q, _, _ = rule.cap._fund(req, top, free, 90, 590)
    else:
        price = p["ask"] if buy else p["upper"]
        q = rule.cap._lot(stock, min(top, free * 100000 // (price * 100009)))
    used, cover, fee, gross = cost(p, q, policy)
    check(
        0 <= used <= free and 0 <= q <= top and rule.cap._lot(stock, q) == q,
        "cash or quantity",
    )
    if q < top:
        nxt = max(200, q + 1) if p["board"] == "star" else q + 100
        check(nxt <= top and cost(p, nxt, policy)[0] > free, "maximal lot")
    if policy == "full" and not buy:
        check(
            used == cover == q * p["upper"] + (q * p["upper"] * 9 + 99999) // 100000,
            "full cover",
        )
    reason = "full" if q == top else "partial" if q else "cash_lot"
    return [q, used, cover, fee, gross, REASONS.index(reason)]


def freeze(day, source):
    plans = source["requests"]
    check(
        source["day"] == day
        and source["live"] is False
        and source["confirmed_credit"] is None
        and source["confirmed_stock"] is None,
        "frozen authority",
    )
    prev.base.verify_plans(day, {"plans": plans, "free_fen": source["free_fen"]})
    check(
        len({p["id"] for p in plans}) == len(plans)
        and [p["ns"] for p in plans] == sorted(p["ns"] for p in plans),
        "sequence",
    )
    for p in plans:
        check(
            p["requested"] == (0 if p["unpriced"] else p["demand"])
            and p["unpriced"] == (p["side"] == "sell" and not p["upper"])
            and all(
                type(p[k]) is int
                and rule.cap._lot((p["market"], p["code"]), p[k]) == p[k]
                for k in ("q", "requested")
            ),
            "quantity cap",
        )
    scenarios = []
    for limit, direction, budget, policy in ARMS:
        free = budget
        rows = []
        for p in plans:
            o = order(p, limit, direction, policy, free)
            free -= o[1]
            check(0 <= free <= budget, "prefix")
            rows.append(o)
        check(sum(line[1] for line in rows) + free == budget, "conservation")
        if (limit, direction, budget, policy) == ("q", "both", BUDGETS[0], "credit"):
            check(
                free == source["free_fen"]
                and all(
                    o[:5]
                    == [
                        p["q"],
                        p["cash_need_fen"],
                        p["sell_cover_fen"],
                        p["open_fee_fen"],
                        p["gross_fen"],
                    ]
                    for p, o in zip(plans, rows, strict=True)
                ),
                "original ledger",
            )
        scenarios.append({"orders": rows, "free_fen": free})
    # Downstream only needs the ex-ante row and frozen quantity, never a post-trade code.
    fields = (
        "id",
        "market",
        "code",
        "board",
        "side",
        "ns",
        "available",
        "bid",
        "ask",
        "upper",
        "demand",
        "requested",
        "q",
        "resid",
        "unpriced",
        "gross_fen",
        "cash_need_fen",
        "open_fee_fen",
        "sell_cover_fen",
    )
    return {
        "day": day,
        "arms": ARMS,
        "fields": FIELDS,
        "reasons": REASONS,
        "requests": [{k: p[k] for k in fields} for p in plans],
        "scenarios": scenarios,
        "released_fen": 0,
        "confirmed_stock": None,
        "eligible": False,
    }
