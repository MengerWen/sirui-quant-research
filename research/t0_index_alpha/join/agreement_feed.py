"""Four-day, roster-complete read boundary for the morning account experiment."""

from dataclasses import dataclass
from math import isfinite
from pathlib import Path

from research.t0_index_alpha import capacity as cap
from research.t0_index_alpha.capacity import valuation
from research.t0_index_alpha.exec import prior_session_reference as prior
from research.t0_index_alpha.ledger import account, run

from . import active

DAYS = tuple(d.isoformat() for d in valuation.DECISIONS)
CUTS = prior.D, prior.EXIT
SEC = prior.sim.SEC


@dataclass(frozen=True)
class Inputs:
    valuation_root: Path
    roster_root: Path
    feed_root: Path
    initial_sha256: str
    days: dict
    synthetic: bool

    def pins(self, day):
        if day not in DAYS:
            raise ValueError("research date")
        pins = self.days[day]
        if (
            set(pins) != {"roster", "pre", "post", "reference", "end"}
            or not all(cap._digest(x) for x in pins.values())
            or pins["pre"] == pins["post"]
        ):
            raise ValueError("independent external pins")
        return pins


def by_code(rows):
    out = {}
    for r in rows:
        c = r["code"]
        cap._board((r["exchange"], c))
        if c in out:
            raise ValueError("duplicate security")
        out[c] = r
    return out


def initialize(src):
    doc = valuation.load_initial(src.valuation_root, src.initial_sha256)
    if doc.get("synthetic", False) is not src.synthetic:
        raise ValueError("inventory source mode")
    init = by_code(doc["rows"])
    cash = cap._integer(doc["cash_fen"])
    if (
        doc["asof"] != prior.PRIOR[DAYS[0]]
        or doc["nav_fen"] != valuation.NAV
        or type(src.synthetic) is not bool
    ):
        raise ValueError("initial identity")
    shares = {}
    marks = {}
    for c, p in init.items():
        n = cap._integer(p["shares"])
        if n:
            shares[c] = n
            marks[c] = cap._integer(p["price_fen"], 1) / 100
        if p["amount_fen"] != n * (p["price_fen"] or 0):
            raise ValueError("inventory cost")
    if sum(p["amount_fen"] for p in init.values()) + cash != valuation.NAV:
        raise ValueError("initial NAV")
    return init, account.Seed(cash / 100, shares, marks, *active.Active.fee_rates)


def reference(src, day, pins, init):
    codes, _ = prior.universe(
        day.isoformat(), src.roster_root / (day.isoformat() + ".json"), pins["roster"]
    )
    doc = valuation.load_reference(src.valuation_root, day, pins["reference"])
    if doc.get("synthetic", False) is not src.synthetic:
        raise ValueError("partition source mode")
    rows = by_code(doc["rows"])
    if rows.keys() != init.keys():
        raise ValueError("reference coverage")
    up, down = {}, {}
    for c, r in rows.items():
        if r["exchange"] != init[c]["exchange"]:
            raise ValueError("reference exchange")
        if r["valid_prices"] is True:
            lo, base, hi = (
                cap._integer(r[k + "_fen"], 1)
                for k in ("limit_down", "prev_close", "limit_up")
            )
            if not lo <= base <= hi:
                raise ValueError("reference limits")
            up[c], down[c] = hi / 100, lo / 100
    return codes, account.Day(day.isoformat(), up, down, {})


def mark(src, day, pins, previous, init, market, cash_fen):
    doc = valuation.load_end(src.valuation_root, day, pins["end"])
    if doc.get("synthetic", False) is not src.synthetic:
        raise ValueError("partition source mode")
    rows = by_code(doc["rows"])
    if (
        doc["reference_sha256"] != pins["reference"]
        or doc["previous_sha256"] != previous
        or rows.keys() != init.keys()
        or doc["cash_fen"] != cash_fen
    ):
        raise ValueError("valuation chain")
    stock = 0
    for c, r in rows.items():
        p = init[c]
        if (r["exchange"], r["shares"]) != (p["exchange"], p["shares"]):
            raise ValueError("frozen inventory mismatch")
        if p["shares"]:
            px = cap._integer(r["close_fen"], 1)
            market.close[c] = px / 100
            stock += p["shares"] * px
            if r["market_value_fen"] != p["shares"] * px:
                raise ValueError("valuation row")
    if stock != doc["market_value_fen"] or stock + cash_fen != doc["nav_fen"]:
        raise ValueError("valuation NAV")
    return doc["nav_fen"]


def batch(rows, day, ns, codes):
    # Exactly one cut, without groupby look-ahead into the next decision.
    for c in codes:
        r = next(rows, None)
        exchange = "XSHG" if c.startswith("6") else "XSHE"
        if (
            not isinstance(r, dict)
            or type(r["decision_ns"]) is not int
            or (r["date"], r["exchange"], r["code"], r["decision_ns"])
            != (day, exchange, c, ns)
            or not isinstance(r["reason"], str)
            or not r["reason"]
        ):
            raise ValueError("roster key or feed order")
        yield r


def book(r, raw, pre):
    key = r["date"], r["exchange"], r["code"]
    if "event_ns" not in raw or "received_ns" not in raw:
        return None, "missing_clock"
    b = active.Book(*key, **raw)
    d = r["decision_ns"]
    try:
        b.wire(key)
    except active.InvalidClock as exc:
        return None, str(exc)
    except active.InvalidDepth:
        return None, "invalid_depth"
    if not b.official:
        return None, "unofficial"
    if pre:
        if b.received_ns > d - SEC or b.event_ns < 34200 * SEC:
            return None, "outside_cutoff"
    elif not (d < b.event_ns and d + 3 * SEC <= b.received_ns <= d + 6 * SEC):
        return None, "outside_execution"
    for ladder, total, sign in ((b.asks, b.ask_total, 1), (b.bids, b.bid_total, -1)):
        if len(ladder) != 10 or sum(n for _, n in ladder) > total:
            return None, "invalid_depth"
        prev = None
        for p, n in ladder:
            if not n:
                break
            if prev and sign * (p - prev) <= 0:
                return None, "unordered"
            prev = p
    if b.bids[0][0] and b.asks[0][0] and b.bids[0][0] >= b.asks[0][0]:
        return None, "crossed"
    return b, ""


def snapshot(rows):
    audit = {}
    books = {}
    for r in rows:
        c = r["code"]
        strength = r.get("strength")
        sha = r.get("window_sha256")
        status = r["reason"]
        if (
            status in ("ok", "neutral")
            and r["decision_ns"] == prior.D
            and (
                type(strength) is not float
                or not isfinite(strength)
                or abs(strength) > 1
                or (strength == 0) != (status == "neutral")
                or not cap._digest(sha)
            )
        ):
            raise ValueError("unsigned direction or window")
        b, problem = (
            book(r, r["book"], True)
            if r["book"] is not None
            else (None, "missing_book")
        )
        if status in ("same_r", "invalid_clock", "missing_clock", "invalid_depth"):
            b, problem = None, status
        if b:
            books[c] = b
        audit[c] = {
            "reason": status,
            "strength": strength,
            "window_sha256": sha,
            "book_reason": problem,
            "received_ns": b.received_ns if b else None,
            "book_sha256": run.digest(r["book"]) if b else None,
        }
    return audit, books


def candidates(rows, selected):
    reports = {}
    books = {}
    for r in rows:
        c = r["code"]
        data = r["books"]
        problem = r["reason"]
        if not isinstance(data, list):
            raise TypeError("candidate list")
        if problem == "ok":
            if not data:
                problem = "missing_book"
            elif len(data) > 1:
                problem = (
                    "same_r"
                    if data[0].get("received_ns") == data[1].get("received_ns")
                    else "multiple_candidates"
                )
            else:
                b, err = book(r, data[0], False)
                problem = err or "ok"
                if b and c in selected:
                    books[c] = (b,)
        reports[c] = problem
    return reports, books
