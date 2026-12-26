"""Read-only opening checks against an independently pinned continuous ledger."""

from collections import Counter
from dataclasses import dataclass
from datetime import date

from . import stream as s
from .day_source import encode
from .inventory import _number, _tick
from .lineage import require
from .projection import sha


@dataclass(frozen=True)
class Check:
    status: str
    ownership: s.Carry | None = None
    sellable: dict | None = None
    event: str | None = None
    target: s.Opening | None = None


def input_pin(packet, project):
    return sha(encode([packet, sorted(project.items())]))


def _roster(keys, day):
    stocks = {s._stock(k, day) for k in keys}
    require(stocks and len(stocks) == len(keys), "empty or duplicate roster")
    return stocks


def _decision(packet, day, received):
    """Compare independent active and effective rosters, never weight keys as membership."""
    proofs = packet["proofs"]
    if not all(s._digest(proofs.get(k)) for k in ("event", "members", "active")):
        return None
    event = packet.get("event")
    if not event or not all(
        event.get(k) for k in ("active", "current", "published", "effective", "vintage")
    ):
        return None
    if (
        event.get("asof") != str(day)
        or len({proofs[k].lower() for k in ("event", "members", "active")}) != 3
        or s._time(event["published"]) > received
        or s._time(event["effective"]) > received
    ):
        return None
    active = _roster(event["active"], day)
    current = _roster(event["current"], day)
    if active == current:
        return "unchanged"
    if (
        packet.get("snapshot") != packet["previous"]
        or packet.get("weight_vintage") != event["vintage"]
        or not s._digest(proofs.get("weights"))
        or proofs["weights"].lower()
        in {proofs[k].lower() for k in ("event", "members", "active")}
    ):
        return "pending"
    release = s._release(packet.get("release"), received, proofs)
    if (
        release is None
        or set(release.members) != current
        or any(w <= 0 for _, w in release.weights_ppb)
    ):
        return "pending"
    return "rebalance"


def check(day: date, ns: int, packet, project, pin, checkpoint, ledger_pin):
    """After initialization only. Pins must come from the independent manifest for this arm."""
    from research.t0_index_alpha.ledger import continuous, run

    s.bind(day, packet)
    require(day != s.DAYS[0] and input_pin(packet, project) == pin, "opening identity")
    at = s._stamp((day, ns))
    s._session_end(ns)
    if not packet.get("received") or not packet.get("completed"):
        return Check("clock")
    received = s._time(packet["received"])
    if not (
        received[0] == day
        and 0 < received[1]
        and received <= s._time(packet["completed"]) <= at
    ):
        return Check("clock")
    if checkpoint is None or ledger_pin is None:
        return Check("ledger")
    body = checkpoint["body"]
    state = body["state"]
    require(
        run.digest(body) == checkpoint["sha256"] == ledger_pin
        and body["date"] == state["date"] == packet["previous"]
        and packet["ledger_pin"] == ledger_pin,
        "prior identity",
    )
    spot = continuous._opening_snapshot(state)
    if spot is None or body["spot_open"] is None:
        return Check("ledger_only")
    proofs = packet["proofs"]
    settled = packet.get("settled")
    if (
        not s._digest(proofs.get("settlement"))
        or not settled
        or packet.get("ledger") is None
    ):
        return Check("settlement")
    continuous._reconcile(day, packet["ledger"], body)
    prev = s.PREV[day]
    old = body["spot_open"]
    prior = s.Carry(prev, old["cash"], {tuple(k): v for k, v in old["shares"]})
    carry = s._settle(day, packet["ledger"], prior)
    certified = {s._stock(k, prev): s._integer(q, 1) for k, q in settled["shares"]}
    if (
        len(certified) != len(settled["shares"])
        or certified != carry.held
        or s._integer(settled["cash"]) != carry.cash
    ):
        return Check("settlement")
    if not s._digest(proofs.get("action")):
        return Check("action")
    rows = {}
    for row in packet["rows"]:
        stock = s._stock(row["stock"], day)
        require(stock not in rows and not row.keys() - s.ROW, "opening rows")
        rows[stock] = row
    for stock in carry.held:
        s._stock(stock, day)
        if rows.get(stock, {}).get("action") != "none":
            return Check("action")
    event = _decision(packet, day, received)
    issues = Counter(
        k
        for k in s.PROOFS
        if k not in ("members", "weights") and not s._digest(proofs.get(k))
    )
    if str(proofs.get("sellable")).lower() == proofs["settlement"].lower():
        issues["sellable"] += 1
    available = {}
    for stock, q in carry.held.items():
        row = rows[stock]
        px, _ = s._check(row, day, stock, project, q, issues)
        if px != _tick(_number(state["marks"].get(stock[1]))):
            issues["prior_close"] += 1
        available[stock] = 0 if row.get("halted") else row.get("sellable")
    if issues:
        return Check(",".join(sorted(issues)), carry, event=event)
    if event == "rebalance":
        opening = s.adapt(day, ns, packet, project, prior)
        if not opening.issues:
            return Check("target_only", carry, available, event, opening)
        event = "pending"
    return Check(
        "verified_carry" if event == "unchanged" else "event_gap",
        carry,
        available,
        event,
    )
