"""Frozen W18 application -> offline snapshot evidence plan. No quote access."""

from collections import defaultdict

from .reserve import ARMS, FIELDS, check, cost, prev, rule

INDEX = (5, 7, 1, 3)
H = (3, 4)
S = 10**9
M = 60 * S
SESSIONS = ((570 * M, 690 * M), (780 * M, 897 * M))
MAX_ROWS = 50000
MAX_BYTES = 4194303
COLS = ["data_time", "source_receive_time", "source_time_basis"] + [
    f"{side}_{field}_{level}"
    for side in ("ask", "bid")
    for field in ("price", "qty")
    for level in range(1, 11)
]
GATEWAY = {
    "relay_page.cpp": "62d3bf4892257131594aa462e65ef4e5b0e511239ea76edcd0e35cc8ae39f5a4",
    "replay.hpp": "59af3599f2abfaa618539ba8eaab750a6702bdf219d09560f25c4d384206c7b5",
}
CONTRACT = {
    "columns": COLS,
    "table": "snapshot",
    "ns": "Asia/Shanghai since midnight",
    "pre": "D-6s<=E<D and E<R<=D",
    "pre_limit": "independent latest decision quote, tighter D-3s<=E<D for phase check",
    "base": "D<E<R and D+3s<=R<=D+6s",
    "strict": "D+3s<E<R<=D+6s",
    "group": "first eligible R batch, never skip conflict",
    "limit": "open uses original order. Close requires independent executable quote and limit. Upper is collateral only.",
    "ack_ns": 50_000_000,
    "clock": "official E and independent R with proven timezone and coverage; no inferred clocks",
    "max_rows": MAX_ROWS,
    "max_bytes": MAX_BYTES,
    "action": "offline planning only",
    "authorized_queries": 0,
    "required": [
        "pre_quote",
        "feature_completion",
        "allocation_clock",
        "independent_exit_limit",
        "entry_depth",
        "exit_depth",
        "confirmed_stock",
        "actual_receipts",
        "terminal_mark",
        "verified_day_band",
    ],
}
PLAN_FIELDS = (
    "intents",
    "funded",
    "entry_legs",
    "exit_legs",
    "distinct_decisions",
    "pages",
    "merged",
    "rows_cap",
    "bytes_cap",
    "same_end",
    "lunch",
    "shortened",
    "outside_session",
    "phase_zero",
    "legacy_date_and_session",
)


def phase(d):
    start, end = next(((a, b) for a, b in SESSIONS if a <= d < b), (0, 0))
    check(start <= d - 6 * S and d + 6 * S < end, "session window")
    return d - 6 * S, d + 6 * S


def pages(day, orders, indices):
    # The pre/post cut stays attached to every decision even when requests share a page.
    windows = defaultdict(lambda: defaultdict(list))
    same = lunch = cut = 0
    for i in indices:
        x = orders[i]
        p = x["pre"]
        stock = p["market"], p["code"]
        windows[stock][p["ns"]].append([i, "open"])
        same += x["ends"][0] == x["ends"][1]
        lunch += x["lunch"]
        cut += x["shortened"]
        for j, d in zip(H, x["ends"], strict=True):
            windows[stock][d].append([i, prev.H[j]])
    pages = []
    distinct = legacy = zero = 0
    for (market, code), times in sorted(windows.items()):
        chunk = None
        for d, links in sorted(times.items()):
            lo, hi = phase(d)
            distinct += 1
            zero += d % (3 * S) == 0
            legacy += day == "2024-09-27" and 46800 * S <= d < 53814 * S
            if chunk is None or lo > chunk["end_exclusive_ns"]:
                chunk = {
                    "date": day,
                    "market": market,
                    "code": code,
                    "start_inclusive_ns": lo,
                    "end_exclusive_ns": hi,
                    "decisions": [],
                }
                pages.append(chunk)
            chunk["end_exclusive_ns"] = max(hi, chunk["end_exclusive_ns"])
            chunk["decisions"].append([d, links])
    n = len(indices)
    k = len(pages)
    return pages, [
        len(orders),
        n,
        n,
        2 * n,
        distinct,
        k,
        3 * n - k,
        k * MAX_ROWS,
        k * MAX_BYTES,
        same,
        lunch,
        cut,
        0,
        zero,
        legacy,
    ]


def prepare(day, src, gate):
    check(
        src["day"] == day
        and not src["eligible"]
        and src["released_fen"] == 0
        and src["confirmed_stock"] is None
        and tuple(src["fields"]) == FIELDS
        and tuple(map(tuple, src["arms"])) == ARMS,
        "authority",
    )
    req = src["requests"]
    prev.base.verify_plans(
        day,
        {"plans": req, "free_fen": rule.BUDGET - sum(p["cash_need_fen"] for p in req)},
    )
    check(
        len({p["id"] for p in req}) == len(req)
        and sorted(p["ns"] for p in req) == [p["ns"] for p in req],
        "sequence",
    )
    scenarios = [src["scenarios"][j] for j in INDEX]
    for j, c in zip(INDEX, scenarios, strict=True):
        check(
            len(c["orders"]) == len(req)
            and sum(z[1] for z in c["orders"]) + c["free_fen"] == ARMS[j][2]
            and c["free_fen"] >= 0,
            "budget",
        )
    orders = []
    minimal = {}
    for i, p in enumerate(req):
        sell = p["side"] == "sell"
        arms = [s["orders"][i] for s in scenarios]
        for j, arm in enumerate(arms):
            q = arm[0]
            check(
                0 <= q <= p["q"]
                and q == rule.cap._lot((p["market"], p["code"]), q)
                and (sell or j >= 2 or not q)
                and list(cost(p, q, "full")) == arm[1:5],
                "frozen terms",
            )
        t = p["ns"]
        end, _, lunch, cut, _ = prev.schedule(t, prev.H[3])
        close = prev.schedule(t, prev.H[4])[0]
        check(
            close == (689 if t < rule.PM else 896) * M and end > t and close > t,
            "endpoints",
        )
        stress = [a[2] + a[3] - a[4] if sell and a[0] else None for a in arms]
        # Largest integer buyback price such that the whole order, including buyer fees, breaks even.
        flat = [
            (a[4] - a[3]) * 100000 // (100009 * a[0]) if sell and a[0] else None
            for a in arms
        ]
        orders.append(
            {
                "pre": p,
                "arms": arms,
                "pressure_fen": stress,
                "break_even_buy_fen": flat,
                "ends": [end, close],
                "lunch": int(lunch),
                "shortened": int(cut),
                "open_side": p["side"],
                "open_limit_fen": p["bid" if sell else "ask"],
                "exit_side": "buy" if sell else "sell",
                "exit_limit_fen": None,
                "feature_ready_ns": None,
                "confirmed_inventory": None,
                "receipt_ns": None,
            }
        )
        if gate and sell and arms[0][0]:
            minimal.setdefault((p["market"], p["board"], t < rule.PM), i)
    plans = {}
    for label, select in (
        (
            "seller",
            lambda i: any(a[0] for a in orders[i]["arms"]) and req[i]["side"] == "sell",
        ),
        (
            "buyer",
            lambda i: any(a[0] for a in orders[i]["arms"]) and req[i]["side"] == "buy",
        ),
        ("primary", lambda i: orders[i]["arms"][0][0] > 0),
        ("pilot", lambda i: i in minimal.values()),
    ):
        indices = [i for i in range(len(req)) if select(i)]
        items, budget = pages(day, orders, indices)
        plans[label] = {"pages": items, "budget": budget}
    return {
        "day": day,
        "orders": orders,
        "plans": plans,
        "eligible": False,
        "queries": 0,
        "existing_verified_pages": 0,
    }
