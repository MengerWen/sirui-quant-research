"""W28 terminal-only, offline. The page compiler never invokes a reader."""

import re
from collections import Counter
from datetime import datetime
from itertools import combinations
from math import fsum
from pathlib import Path
from pkgutil import get_data

from algobench.anchors import l1_io
from research.t0_index_alpha.capacity import close_pages, inventory
from research.t0_index_alpha.model import sealed_import as sealed

from .reference import agree, number

MODEL = "8feb69fb6d97c06c7577be06434b12ff340c13cf"
CAPACITY = "99af12709eb15693ee0f78d6b39ae312c32e69a7"
PIN = "5024ba35f2e33a0f6e111bad9ecfa24564519662e91ec6714fa3d49bb7bba32b"
DAYS = ("2024-12-16", "2024-12-17", "2024-12-20", "2024-12-25")
COUNTS = (20, 16, 11, 13)
ARMS = ("T", "D", "B")
COLUMNS = close_pages.COLUMNS
SCALE = 10**7
EXPECTED = {
    "sealed_import": "1d9334659e22dafe9421d667bbcbfd72db216ba273e0a4add1c83914e04b01a8",
    "close_pages": "d4b21d771223bea02add78a1b15795c91012d11c99303462b3a27c23a5069bf4",
    "inventory": "0434c29f51c62496d269c06278c204dddb83db1dcff0ea0067c47c11c66b0ca3",
    "valuation": "c99f3945b2616d519f54954538fc330d55fb26a47173142b7ee3964c23b1763a",
    "l1_io": "e72308e7a358a6934ce8d394ba9f915b2e223c7ce7bc492ee1483673b4c6a2ba",
}


def need(ok):
    if not ok:
        raise ValueError("W28 scope, identity or conservation failure")


def verify_sources():
    sources = {}
    for name in EXPECTED:
        pkg = {"sealed_import": sealed.__package__, "l1_io": l1_io.__package__}.get(
            name, inventory.__package__
        )
        sources[name] = sealed.digest(get_data(pkg, name + ".py").replace(b"\r\n", b"\n"))
    need(sources == EXPECTED and DAYS == sealed.DAYS and tuple(sealed.ARMS) == ARMS)
    need(not set(DAYS).intersection(close_pages.CONTRACTS["close"][2]))
    need(l1_io.day_columns("daily_bar", COLUMNS) == COLUMNS)
    for name in ("close_mark", "close_check"):
        sources[name] = sealed.digest(
            Path(__file__).with_name(name + ".py").read_bytes().replace(b"\r\n", b"\n")
        )
    return sources


def budget(n):
    return {
        "pages": n,
        "max_rows_per_page": 2,
        "max_bytes_per_page": 4096,
        "timeout_s": 8,
        "expected_rows_at_most": n,
        "payload_budget_bytes": 4096 * n,
        "attempt_seconds_sum": 8 * n,
        "automatic_retries": 0,
        "execution_authorized": False,
    }


def page_hash(day, c):
    need(day in DAYS and re.fullmatch(r"(?:00[0-3]|30[0-2])[0-9]{3}", c))
    text = l1_io.sql_l1_day_page(
        "daily_bar", day=day, lower=c, upper=c, exchange="XSHE", columns=COLUMNS
    )
    need(text.count(c + ".XSHE") == 2 and day in text)
    return sealed.digest(text.encode())


def _arm(day, arm, rows):
    positions = {}
    costs = []
    matches = []
    paid = sales = unknown = 0
    for t in rows:
        c = t["code"]
        need(re.fullmatch(r"(?:00[0-3]|30[0-2])[0-9]{3}", c))
        need(t["leg_id"] == t["event_id"] == sealed.fp([sealed.VERSION, day, arm, c]))
        need(
            t["official_eligible"] is False
            and all(
                t[k] is None
                for k in ("raw_close_fen", "close_source", "close_value_yuan", "liquidation_fee_yuan")
            )
        )
        left = t["pending"]
        a, b = t["paid_1e7"], t["proceeds_1e7"]
        for v in (a, b, left):
            need(v is None or (type(v) is int and v >= 0))
        need(t["missing_mark"] is bool(left) and sum(t["pending_reasons"].values()) == (left or 0))
        if a is None:
            need(not left and b is None)
            unknown += 1
        if left:
            need(a and 0 < number(t["pending_cost_yuan"]) <= a / SCALE + 1e-7)
            positions[c] = left
        else:
            need(t["pending_cost_yuan"] is None)
        need((t["matched_yuan"] is not None) == bool(b))
        costs.append(number(t["pending_cost_yuan"] or 0))
        matches.append(number(t["matched_yuan"] or 0))
        agree(((b or 0) - (a or 0)) / SCALE, matches[-1] - costs[-1])
        need((a or 0) % 100009 == 0 and (b or 0) % 99941 == 0)
        paid += a or 0
        sales += b or 0
    cash = sales - paid
    agree(cash / SCALE, fsum(matches) - fsum(costs))
    need(0 <= paid <= sealed.CASH)
    return positions, {
        "rows": len(rows),
        "missing_entry_fill": unknown,
        "pending_keys": len(positions),
        "pending_shares": sum(positions.values()),
        "buy_fee_1e7": paid // 100009 * 9,
        "sell_fee_1e7": sales // 99941 * 59,
        "cash_delta_1e7": cash,
        "conditional_cash_1e7": sealed.CASH + cash,
        "pending_cost_yuan": fsum(costs),
        "paired_net_yuan": fsum(matches) if sales else None,
    }


def freeze(root, pin, day):
    """Local to the original machine. Read only manifest, three terminals and missing."""
    need(day in DAYS and re.fullmatch("[0-9a-f]{64}", pin))
    env = sealed.pinned(root / "manifest.json", pin)
    manifest = env["data"]
    identity = {k: v for k, v in manifest.items() if k not in ("daily", "needs", "evidence")}
    need(env["identity"] == sealed.fp(identity) and env["sha256"] == sealed.fp(manifest))
    need(
        identity["details"] == sealed.DETAILS
        and identity["phases"] == list(sealed.PHASES)
        and identity["dates"] == list(DAYS)
        and identity["arms"] == sealed.ARMS
        and identity["independent_days"] is True
    )
    need(
        identity["module"] == EXPECTED["sealed_import"]
        and identity["amount_scale"] == SCALE
        and identity["cash_1e7"] == sealed.CASH
        and identity["decision_ns"] == [sealed.OPEN, sealed.CLOSE]
    )
    need(set(manifest["daily"]) == set(manifest["needs"]) == set(DAYS))
    daily = manifest["daily"][day]
    need(set(daily) == set(ARMS))
    holdings = {}
    amounts = {}
    for arm in ARMS:
        rows = sealed.read_phase(root, pin, day, arm, "terminal")
        holdings[arm], amounts[arm] = _arm(day, arm, rows)
    keys = sorted(set().union(*holdings.values()))
    missing = [
        {"date": day, "exchange": "XSHE", "code": c, "arms": [k for k in ARMS if c in holdings[k]]}
        for c in keys
    ]
    desc = manifest["needs"][day]
    packet = sealed.pinned(root / day / "missing.json", desc["file_sha256"])
    need(packet == {"identity": sealed.fp(daily), "data": missing, "sha256": sealed.fp(missing)})
    need(
        desc["unique"] == len(keys)
        and desc["arm_rows"] == sum(map(len, holdings.values()))
        and desc["keys_sha256"] == sealed.fp(keys)
    )
    return {
        "day": day,
        "keys": keys,
        "holdings": holdings,
        "amounts": amounts,
        "manifest": pin,
        "pages": {c: page_hash(day, c) for c in keys},
    }


def _prices(state, packet):
    """A separately pinned single-batch cache. Publication time is not inferred."""
    day = state["day"]
    if packet is None:
        return {}, {"no_cache": len(state["keys"])}
    need(
        packet["date"] == day
        and packet["manifest"] == state["manifest"]
        and packet["provider"] == "DorisL1"
        and packet["table"] == "daily_bar"
        and packet["exchange"] == "XSHE"
        and packet["fields"] == list(COLUMNS)
        and packet["currency"] == "CNY"
        and packet["unit"] == "yuan_per_share"
        and packet["adjustment"] == "none"
        and packet["price_type"] == "official_close"
        and re.fullmatch("[0-9a-f]{64}", packet["source_review_sha256"])
    )
    fetched = datetime.fromisoformat(packet["fetched_at"])
    end = datetime.fromisoformat(day + "T15:00:00+08:00")
    need(fetched.utcoffset() is not None and fetched > end)
    pages = packet["pages"]
    need(len(pages) == len(state["keys"]))
    valid = set()
    for page in pages:
        c = page["lower"]
        need(
            c in state["pages"]
            and c not in valid
            and c == page["upper"]
            and page["table"] == "daily_bar"
            and page["date"] == day
            and page["exchange"] == "XSHE"
            and page["status"] == "complete"
            and page["sql_sha256"] == state["pages"][c]
            and page["query_count"] == 1
            and page["read_rows"] == page["retained_rows"] in (0, 1)
            and 0 <= page["bytes_read"] <= 4096
        )
        valid.add(c)
    expected = {p["lower"] for p in pages if p["retained_rows"]}
    seen = set()
    result = {}
    rejected = Counter()
    if len(valid) > len(expected):
        rejected["absent"] = len(valid) - len(expected)
    for bar in packet["records"]:
        need(set(bar) == set(COLUMNS) and bar["date"] == day)
        symbol = bar["order_book_id"]
        c = symbol.removesuffix(".XSHE")
        need(symbol == c + ".XSHE" and c in expected and c not in seen)
        seen.add(c)
        vol, turn = (inventory._number(bar[k]) for k in ("volume", "total_turnover"))
        raw = inventory._number(bar["close"])
        if vol is None or vol <= 0 or turn is None or turn <= 0:
            rejected["halt_or_no_activity"] += 1
        elif raw is None or raw > 10**9 or not (fen := inventory._tick(raw)):
            rejected["invalid_close"] += 1
        else:
            result[c] = fen
    need(seen == expected)
    return result, dict(rejected)


def value(state, packet=None):
    """Return only aggregate diagnostics. Values are cash deltas plus signed stock values."""
    prices, rejected = _prices(state, packet)
    holds = state["holdings"]

    def mark(pos, cash):
        missing = pos.keys() - prices.keys()
        mv = None if missing else sum(prices[c] * n for c, n in pos.items())
        return {
            "unmarked_keys": len(missing),
            "value_fen": mv,
            "known_flow_marked_yuan": None if mv is None else (cash + mv * 100000) / SCALE,
        }

    arms = {}
    for k, r in state["amounts"].items():
        arms[k] = r | mark(holds[k], r["cash_delta_1e7"])
    diff = set()
    pairs = {}
    for a, b in combinations(ARMS, 2):
        gap = arms[a]["cash_delta_1e7"] - arms[b]["cash_delta_1e7"]
        delta = {c: n for c in state["keys"] if (n := holds[a].get(c, 0) - holds[b].get(c, 0))}
        common = sum(min(n, holds[b].get(c, 0)) for c, n in holds[a].items())
        diff.update(delta)
        need(
            2 * common + sum(map(abs, delta.values()))
            == arms[a]["pending_shares"] + arms[b]["pending_shares"]
        )
        row = mark(delta, gap)
        if arms[a]["value_fen"] is not None and arms[b]["value_fen"] is not None:
            need(row["value_fen"] == arms[a]["value_fen"] - arms[b]["value_fen"])
        pairs[a + "-" + b] = {
            "common_shares": common,
            "difference_keys": len(delta),
            "cash_difference_1e7": gap,
            **row,
            "account_difference_yuan": None,
        }
    return {
        "date": state["day"],
        "arm_rows": sum(map(len, holds.values())),
        "unique": len(state["keys"]),
        "difference_keys": len(diff),
        "remaining_difference_keys": len(diff - prices.keys()),
        "priced": len(prices),
        "rejected": rejected,
        "budget": budget(len(state["keys"])),
        "page_plan_sha256": sealed.fp(state["pages"]),
        "source_review_sha256": packet["source_review_sha256"] if packet else None,
        "fetched_at": packet["fetched_at"] if packet else None,
        "arms": arms,
        "pairs": pairs,
        "historical_availability_ns": None,
        "liquidation_fee_yuan": None,
        "account_net_yuan": None,
    }
