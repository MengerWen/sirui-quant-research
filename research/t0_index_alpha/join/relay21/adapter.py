"""Immutable W19 pre-orders into independent event ledgers. Prices in fen."""

from dataclasses import dataclass
from math import floor
from pathlib import Path

from research.t0_index_alpha.factor import reserve, tail_plan
from research.t0_index_alpha.ledger import events

from ..after.launch import encode, require, sha
from ..reconcile import read

CENT = 100000
MODES = ("solo", "both", "isolated", "relay")
ARMS = [list(reserve.ARMS[i]) for i in tail_plan.INDEX]


def frozen(root, pin, binding, day):
    """Read only the signed pre partition; no outcomes, weights or price lookup."""
    require(
        sha(encode(binding)) == pin
        and day in binding["days"]
        and day <= "2025-09-30"
        and binding["arms"] == ARMS,
        "calendar or version",
    )
    path = Path(root) / "join" / (day + ".json")
    x = read(path, binding["chain"][day][0])
    require(
        x["pins"]
        == {
            "day": day,
            "protocol": binding["protocol"],
            "parent": binding["parent"][day][0],
        },
        "order provenance",
    )
    validate(day, x["result"])
    return x["result"]


def validate(day, doc):
    require(
        doc["day"] == day
        and doc["eligible"] is False
        and doc["queries"] == 0
        and day <= "2025-09-30",
        "pre scope",
    )
    rows = doc["orders"]
    req = [x["pre"] for x in rows]
    tail_plan.prev.base.verify_plans(
        day,
        {
            "plans": req,
            "free_fen": reserve.rule.BUDGET - sum(p["cash_need_fen"] for p in req),
        },
    )
    require(
        len({p["id"] for p in req}) == len(rows)
        and [p["ns"] for p in req] == sorted(p["ns"] for p in req),
        "pre keys",
    )
    free = [a[2] for a in ARMS]
    for x in rows:
        p = x["pre"]
        require(
            x["open_side"] == p["side"]
            and x["open_limit_fen"] == p["ask" if p["side"] == "buy" else "bid"]
            and x["exit_side"] == ("buy" if p["side"] == "sell" else "sell")
            and all(
                x[k] is None
                for k in (
                    "feature_ready_ns",
                    "exit_limit_fen",
                    "receipt_ns",
                    "confirmed_inventory",
                )
            ),
            "pre evidence",
        )
        require(
            list(x["ends"])
            == [
                tail_plan.prev.schedule(p["ns"], tail_plan.prev.H[h])[0]
                for h in tail_plan.H
            ],
            "scheduled endpoint",
        )
        for i, (spec, o) in enumerate(zip(ARMS, x["arms"], strict=True)):
            require(
                o == reserve.order(p, "q", spec[1], "full", free[i]), "allocation drift"
            )
            free[i] -= o[1]
    return rows


@dataclass(frozen=True)
class Evidence:
    day: str
    market: str
    code: str
    leg: str
    side: str
    decision: int
    received: int
    ready: int
    mature: str
    fold: str
    digest: str
    price: int


def cash_units(p, n):
    return reserve.cost(p, n, "full")[0] * CENT


class Account:
    """The extra spending ceiling cannot unlock sale proceeds from an open sell-first leg."""

    def __init__(self, state, day, sellable, budget, mode):
        require(
            mode in MODES
            and budget in reserve.BUDGETS
            and state["buy_fee"] == 0.00009
            and state["sell_fee"] == 0.00059,
            "budget, fees or mode",
        )
        self.q = events.SettlementQueue(
            state, day, parallel_legs=True, sellable=sellable
        )
        self.date = day.date
        self.mode = mode
        self.index = reserve.BUDGETS.index(budget) + (0 if mode == "solo" else 2)
        require(isinstance(sellable, dict), "sellability evidence")
        self.balance = min(budget, max(0, floor(state["free"] * 100 + 1e-6))) * CENT
        self.initial = self.balance
        self.debited = 0
        self.sent = {}
        self.blocked = set()
        self.trace = []
        self.sold = {}
        self.released = 0

    def advance(self, ns):
        for u in self.q.advance(ns):
            intent, p = self.sent[u["order_id"]]
            leg = intent.leg_id
            if u["terminal"] and u["reason"] == "missing_report":
                self.blocked.add(leg)
                continue
            if self.mode != "relay":
                continue
            n = intent.qty
            credit = 0
            if u["terminal"]:
                if intent.kind == "open":
                    credit = cash_units(p, n) - cash_units(p, n - u["cancelled"])
            else:
                require(u["ns"] >= u["fill_ns"] + 50000000, "early ack")
                qty = u["qty"]
                gross = round(u["price"] * 100) * qty
                if intent.kind == "open":
                    if intent.side == "sell":
                        self.sold.setdefault(leg, []).append(
                            [qty, round(u["price"] * 100)]
                        )
                elif intent.side == "sell":
                    credit = gross * 99941
                else:
                    # Keep the unsatisfied quantity fully reserved; release no profit on a cover.
                    left = qty
                    net = 0
                    while left:
                        part = self.sold[leg][0]
                        take = min(left, part[0])
                        net += take * part[1] * 99941
                        left -= take
                        part[0] -= take
                        if not part[0]:
                            self.sold[leg].pop(0)
                    credit = qty * p["upper"] * 100009 + min(0, net - gross * 100009)
            self.released += credit
            self.balance += credit
            require(self.balance >= 0, "negative budget")

    def submit(self, x, opening, ns, seq, evidence, execute):
        p = x["pre"]
        leg = p["id"]
        c = p["code"]
        side = p["side"] if opening else x["exit_side"]
        kind = "open" if opening else "close"
        require(ns == (p["ns"] if opening else x["ends"][1]), "decision clock")
        self.advance(ns)
        v = self.q.view(c, leg)
        free = min(self.balance // CENT, max(0, floor(v["free"] * 100 + 1e-6)))
        static = x["arms"][self.index][0] if opening else v["closable"]
        t = {
            "leg": leg,
            "ns": ns,
            "kind": kind,
            "free_fen": free,
            "old": v["old"],
            "frozen_qty": static,
            "sent": 0,
            "reason": "",
        }
        self.trace.append(t)
        if opening:
            cap = static if self.mode in ("solo", "both") else p["q"]
            limit = reserve.rule.cap._lot((p["market"], c), min(cap, v["old"]))
            qty = (
                reserve.order(dict(p, q=limit), "q", "both", "full", free)[0]
                if limit
                else 0
            )
            if not qty:
                t["reason"] = (
                    "static_zero" if not cap else "old" if not limit else "cash"
                )
                return
        else:
            qty = (
                events.legal_close_quantity(
                    market=p["market"],
                    board=events.relay.infer_board(c),
                    side=side,
                    filled_shares=static,
                    sellable_shares=v["settled"],
                ).close_shares
                if static
                else 0
            )
            if not qty:
                t["reason"] = "no_confirmed_lot"
                return
        if p["side"] == "sell" and (
            not p["upper"] or v["limit_up"] != p["upper"] / 100
        ):
            t["reason"] = "band"
            return
        e = evidence(self.date, p["market"], c, leg, side, ns)
        if e is None:
            t["reason"] = "missing_evidence"
            return
        require(
            (e.day, e.market, e.code, e.leg, e.side, e.decision)
            == (self.date, p["market"], c, leg, side, ns),
            "evidence identity",
        )
        if type(e.price) is not int or e.price <= 0:
            t["reason"] = "missing_price"
            return
        require(
            (
                not opening
                or (e.price == x["open_limit_fen"] and p["available"] <= e.ready)
            )
            and type(e.received) is int
            and type(e.ready) is int
            and 0 < e.received <= e.ready <= ns
            and len(e.digest) == 64
            and all(ch in "0123456789abcdef" for ch in e.digest),
            "quote or clock",
        )
        intent = events.Intent(
            self.date,
            e.market,
            c,
            ns,
            leg + "/" + kind,
            self.mode,
            side,
            leg + "/" + kind,
            leg,
            kind,
            qty,
            e.price / 100,
            e.price / 100,
            e.received,
            e.ready,
            e.fold,
            e.mature,
            e.digest,
            seq,
        )

        def routed(i):
            result = execute(i)
            if result is not None:
                require(
                    isinstance(result, events.Tape)
                    and all(
                        ns < r.event_ns < r.received_ns
                        and ns + 3 * 10**9 <= r.received_ns <= ns + 6 * 10**9
                        for r in result.fills
                    ),
                    "execution evidence",
                )
            return result

        outcome = self.q.send(intent, routed)
        if outcome["reject"]:
            t["reason"] = outcome["reject"]
            return
        self.sent[intent.order_id] = (intent, p)
        if opening:
            self.balance -= cash_units(p, qty)
            self.debited += cash_units(p, qty)
        require(self.balance >= 0, "budget")
        t["sent"] = qty

    def finish(self):
        self.advance(events.relay.DAY)
        state, metrics, rows = self.q.finish()
        require(
            self.initial - self.debited + self.released == self.balance,
            "funding reconciliation",
        )
        require(
            all(
                r.get("observed_report") or r["leg_id"] in self.blocked or r["reject"]
                for r in rows
            ),
            "missing terminal",
        )
        return {
            "state": None if self.blocked else state,
            "unknown": len(self.blocked),
            "orders": rows,
            "trace": self.trace,
            "released_1e7": self.released,
            "remaining_budget_1e7": self.balance,
            "committed_1e7": self.debited,
            "max_error": metrics["max_error"],
        }


def run_day(doc, state, day, sellable, budget, mode, evidence, execute):
    rows = validate(day.date, doc)
    account = Account(state, day, sellable, budget, mode)
    schedule = sorted(
        (ns, opening, i)
        for i, x in enumerate(rows)
        for ns, opening in [(x["pre"]["ns"], True), (x["ends"][1], False)]
    )
    for ns, opening, i in schedule:
        account.submit(rows[i], opening, ns, i, evidence, execute)
    return account.finish()


def consume(
    binding,
    pin,
    out,
    gate_sha,
    revision,
    deps,
    root=Path("/tmp/wenjie-t0ia-factor-w19/outputs"),
):
    """Authenticated pre-orders only. Detail never enters the aggregate output."""
    from ..after.launch import publish

    pilot = binding["pilot"]
    days = binding["days"]
    require(
        len(pilot) == 4
        and len(set(pilot)) == 4
        and set(pilot) <= set(days)
        and sorted(set(days)) == days
        and len(days) == 104,
        "calendar",
    )
    gate = out / "pre-gate.json"
    identity = {"binding": pin, "revision": revision, "deps": deps}
    daily = {}
    if gate_sha:
        import json

        raw = gate.read_bytes()
        require(sha(raw) == gate_sha, "pre gate")
        saved = json.loads(raw)
        require(
            saved["identity"] == identity and sorted(saved["daily"]) == pilot,
            "gate binding",
        )
        daily.update(saved["daily"])
    for day in days if gate_sha else pilot:
        if day in daily:
            continue
        doc = frozen(root, pin, binding, day)
        orders = doc["orders"]
        daily[day] = {
            "requests": len(orders),
            "allocated": [sum(x["arms"][i][0] for x in orders) for i in range(4)],
            "missing_ready": sum(x["feature_ready_ns"] is None for x in orders),
            "sellability": None,
            "realized": None,
        }
    require(
        sum(v["requests"] for v in daily.values()) == (5944 if gate_sha else 273),
        "intent coverage",
    )
    return publish(
        out / "pre.json" if gate_sha else gate, {"identity": identity, "daily": daily}
    )
