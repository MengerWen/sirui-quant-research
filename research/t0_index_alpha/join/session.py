"""One live account, with sizing at decision time and fills behind the execution boundary."""

import math
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import date
from heapq import heappop, heappush

from research.t0_index_alpha import capacity as cap
from research.t0_index_alpha.ledger import account, events, im
from research.t0_index_alpha.ledger.run import digest

from .selector import HeadFirst, Ranking, allocate, checked_release, rank
from .signals import ARMS, Signal, sha, visible


@dataclass(frozen=True)
class Quote:
    mark_fen: int
    received_ns: int
    available_ns: int
    tradable: bool | None
    source_sha256: str
    buy_limit_fen: int
    sell_limit_fen: int
    history_fen: int | None = None
    depth_fen: int | None = None

    def limit(self, side):
        return self.buy_limit_fen if side == "buy" else self.sell_limit_fen


@dataclass(frozen=True)
class Session:
    day: account.Day
    signals: list[Signal]
    quotes: Mapping[int, Mapping[cap.Stock, Quote]]
    releases: tuple[cap.Release, ...]
    new_executor: Callable[[], Callable[[events.Intent], events.Report | None]]
    flatten: tuple[int, ...] = ()  # observation times for closing acknowledged legs
    base: tuple[events.Intent, ...] = ()
    stock_ids: Mapping[cap.Stock, int] | None = None


def exact_units(x, scale):
    n = round(x * scale)
    if abs(n - x * scale) > 1e-6:
        raise ValueError("inexact price or fee units")
    return n


def freeze(session, select):
    """select receives only visible signals of one arm and time. Return (signal, shares) in priority order."""
    frozen = {}
    arms = {}
    folds = set()
    for s in session.signals:
        if (
            s.arm not in ARMS[1:]
            or s.date != session.day.date
            or type(s.fold) is not int
            or s.fold < 0
            or not events.clock(s.decision_ns)
            or not events.window(s.decision_ns)
        ):
            raise ValueError("signal date, time or fold")
        folds.add((s.fold, s.test_start))
        group = arms.setdefault(s.key, set())
        if s.arm in group:
            raise ValueError("duplicate signal")
        group.add(s.arm)
        if s.status == "ok":
            sha(s.source_sha256)
            s.require_visible(s.decision_ns)
            if not (
                date.fromisoformat(s.mature_max)
                < date.fromisoformat(s.test_start)
                <= date.fromisoformat(s.date)
                and math.isfinite(s.score)
                and (s.arm != "F" or math.isfinite(s.residual))
            ):
                raise ValueError("invalid score or timing")
        frozen.setdefault((s.decision_ns, s.arm), []).append(s)
    if len(folds) > 1 or any(a != set(ARMS[1:]) for a in arms.values()):
        raise ValueError("mixed folds or incomplete arms")
    requests = {}
    for (ns, arm), group in sorted(frozen.items()):
        if isinstance(select, HeadFirst):
            requests.setdefault(arm, {})[ns] = rank(select, group, session.stock_ids)
            continue
        visible = {s.key: s for s in group if s.status == "ok"}
        ranked = list(select(tuple(visible.values()))) if visible else []
        rows = []
        for s, q in ranked:
            if visible.pop(s.key, None) != s or type(q) is not int or q <= 0:
                raise ValueError("invalid selection")
            rows.append((s, q))
        rows.extend((s, 0) for s in group if s.status != "ok" or s.key in visible)
        requests.setdefault(arm, {})[ns] = rows
    return requests


class AccountDay:
    def __init__(self, state, session, execute, index):
        self.session = session
        self.day = session.day
        self.state = state
        self.book = b = account.begin(state, self.day)
        self.marks = dict(b.last_mark_px)
        self.held = dict(b.t0_settled_shares)
        # Only acknowledged trades may change the valuation seen by allocation.
        self.cash = b.total_equity_net_rmb - math.fsum(
            q * self.marks[c] for c, q in self.held.items() if q
        )
        self.basis = dict(state["basis"])
        self.proofs = dict(state.get("proofs", {}))
        self.index = index
        self.execute = execute
        self.offset = events.relay._offset(self.day.date)
        self.queue = []
        self.pending = set()
        self.ids = set()
        self.keys = set()
        self.audit = []
        self.rows = []
        self.batches = []
        self.budgets = []
        self.preempted = {}

    def advance(self, until):
        b = self.book
        while self.queue and self.queue[0][0] <= until:
            ns, phase, _, _, i, r, ev, row = heappop(self.queue)
            if phase == 0:
                if (
                    ev.leg_role == "sell_first_exit"
                    and b.total_reserve_deficit_rmb > account.EPS
                ):
                    row["deferred"] = True
                else:
                    getattr(b, "on_" + ev.leg_role + "_fill")(ev)
                continue
            if row.get("deferred"):
                b.on_sell_first_exit_fill(ev)
            matched = events.confirm(b, i, r, ev, self.basis)
            self.pending.remove(i.leg_id)
            if b.total_reserve_deficit_rmb > account.EPS:
                b.replenish_reserve_deficits(self.offset + ns)
            b._assert_invariants(self.offset + ns)
            sign = 1 if i.side == "buy" else -1
            self.cash -= sign * r.qty * r.price + ev.fee_rmb
            self.held[i.code] = self.held.get(i.code, 0) + sign * r.qty
            if r.qty and i.kind == "open":
                self.proofs[i.leg_id] = [i.fold, i.mature_day, i.source_hash]
            if i.leg_id not in self.basis:
                self.proofs.pop(i.leg_id, None)
            row.update(
                report=asdict(r) if row["observed_report"] else None,
                reason=r.reason,
                release_ns=ns,
                matched=matched,
                gross=r.qty * r.price,
                fee=ev.fee_rmb,
                impact=sign * r.qty * (r.price - i.reference),
                free_after_ack=b.free_cash_rmb,
                reserve_after_ack=b.reserved_buyback_cash_rmb,
            )

    def send(self, i):
        b = self.book
        reason = events.validate(i, self.day.date)
        if not reason and not visible(
            i.source_received_ns, i.feature_available_ns, i.decision_ns
        ):
            reason = "missing_evidence"
        key = (i.exchange, i.code, i.decision_ns, i.event_id, i.model_id, i.side)
        if key in self.keys or i.order_id in self.ids:
            raise ValueError("duplicate order")
        self.keys.add(key)
        self.ids.add(i.order_id)
        row = dict(
            **asdict(i),
            free_before=b.free_cash_rmb,
            old_before=b.uncommitted_sellable_shares(i.code),
            gross=0.0,
            matched=0.0,
            fee=0.0,
            impact=0.0,
        )
        self.rows.append(row)
        if not reason:
            reason = events.submit(
                b, i, self.offset + i.decision_ns, self.pending, self.basis
            )
        row.update(reject=reason, free_after_send=b.free_cash_rmb)
        if reason:
            return reason
        if i.kind != "open":
            stock = (i.exchange, i.code)
            self.preempted[stock] = self.preempted.get(stock, 0) + i.qty * exact_units(
                i.limit, 100
            )
        self.pending.add(i.leg_id)
        report = self.execute(i)
        row["observed_report"] = report is not None
        r, ev, release = events.execution(b, i, report)
        for ns, phase in ((r.fill_ns, 0), (release, 1)):
            heappush(self.queue, (ns, phase, i.sequence, i.order_id, i, r, ev, row))
        return ""

    def close(self, ns, quotes):
        # Only acknowledged entries are visible, even if an exchange fill has arrived.
        def priority(key):
            leg = self.book._open_legs[key]
            return (leg.open_date == self.day.date, leg.code, leg.side, key)

        for seq, leg_id in enumerate(sorted(self.proofs, key=priority)):
            if leg_id in self.pending:
                self.audit.append(
                    {
                        "kind": "flatten",
                        "leg_id": leg_id,
                        "decision_ns": ns,
                        "reject": "awaiting_ack",
                    }
                )
                continue
            leg = self.book._open_legs[leg_id]
            exchange = "XSHG" if leg.code.startswith("6") else "XSHE"
            side = "sell" if leg.side == "buy" else "buy"
            kind = "repair" if leg.open_date < self.day.date else "close"
            q = quotes.get((exchange, leg.code))
            if q is None or q.tradable is not True:
                self.audit.append(
                    {
                        "kind": kind,
                        "leg_id": leg_id,
                        "decision_ns": ns,
                        "reject": "no_tradable_quote",
                    }
                )
                continue
            fold, mature, source = self.proofs[leg_id]
            oid = digest([self.day.date, ns, leg_id, kind])
            i = events.Intent(
                self.day.date,
                exchange,
                leg.code,
                ns,
                oid,
                "flatten",
                side,
                oid,
                leg_id,
                kind,
                leg.remaining_shares,
                q.limit(side) / 100,
                q.mark_fen / 100,
                q.received_ns,
                q.available_ns,
                fold,
                mature,
                digest([source, q.source_sha256]),
                seq,
            )
            self.send(i)

    def open(self, ns, quotes, requests):
        b = self.book
        at = (date.fromisoformat(self.day.date), ns)
        plans = {}
        if isinstance(requests, Ranking):
            stocks = {(s.exchange, s.code) for s in requests.signals}
            requests, plans, limits = allocate(
                requests,
                self.day,
                ns,
                quotes,
                self.index,
                self.session.releases,
                {k: b.uncommitted_sellable_shares(k[1]) for k in stocks},
                max(0, math.floor((b.free_cash_rmb + account.EPS) * 100)),
                round(self.state["nav"] * 100),
                exact_units(b.buy_fee_rate, cap.PPM),
                exact_units(b.sell_fee_rate, cap.PPM),
                b._active_locks,
                {
                    leg["code"]
                    for key, leg in self.state["legs"].items()
                    if key in self.proofs
                },
                self.preempted,
            )
            self.budgets.append({"decision_ns": ns, **limits})
        orders = []
        audit = []
        for seq, (s, qty) in enumerate(requests):
            row = {
                "kind": "open",
                "signal": asdict(s),
                "requested": qty,
                "reject": s.status if s.status != "ok" else "",
            }
            if plans:
                row["selection"] = plans[s.key]
                row["reject"] = row["selection"]["reason"]
            self.audit.append(row)
            if not qty:
                row["reject"] = row["reject"] or "not_selected"
                continue
            s.require_visible(ns)
            stock = (s.exchange, s.code)
            q = quotes.get(stock)
            if q is None or s.code not in self.day.up:
                row["reject"] = "missing_quote_or_limits"
                continue
            if not visible(q.received_ns, q.available_ns, ns):
                raise ValueError("invalid quote clock")
            if (
                not self.day.down[s.code]
                <= q.limit(s.side) / 100
                <= self.day.up[s.code]
            ):
                row["reject"] = "price_limit"
                continue
            orders.append(
                cap.Intent(
                    at,
                    stock,
                    s.event_id,
                    s.model_id,
                    s.side,
                    seq,
                    qty,
                    q.limit(s.side),
                    exact_units(self.day.up[s.code], 100),
                    max(s.source_received_ns, q.received_ns),
                    max(s.feature_available_ns, q.available_ns),
                    str(s.fold),
                    date.fromisoformat(s.mature_max),
                    date.fromisoformat(s.test_start),
                    digest([sha(s.source_sha256), q.source_sha256]),
                    q.tradable,
                )
            )
            audit.append(row)
        if not orders:
            return
        held = {
            ("XSHG" if c.startswith("6") else "XSHE", c): q
            for c, q in self.held.items()
            if q
        }
        sellable = {stock: b.uncommitted_sellable_shares(stock[1]) for stock in held}
        marks = {k: (q.mark_fen, q.received_ns) for k, q in quotes.items()}
        if not held.keys() <= marks.keys():
            raise ValueError("missing visible holding mark")
        nav = round(self.cash * 100) + sum(q * marks[k][0] for k, q in held.items())
        acc = cap.Account(
            self.index,
            at,
            nav,
            math.floor((b.free_cash_rmb + account.EPS) * 100),
            held,
            sellable,
        )
        if not plans:
            checked_release(self.index, at, self.session.releases)
        batch = cap.compare(
            at,
            orders,
            [acc],
            self.session.releases,
            marks,
            buy_ppm=exact_units(b.buy_fee_rate, cap.PPM),
            sell_ppm=exact_units(b.sell_fee_rate, cap.PPM),
        )[self.index]
        self.batches.append(
            {
                "decision_ns": ns,
                "tracking": batch["tracking"],
                "totals_fen": batch["totals_fen"],
                "release_sha256": batch["release"].source_sha256
                if batch["release"]
                else None,
                "free_fen": acc.free_fen,
                "cash_used_fen": batch["cash_used_fen"],
            }
        )
        for o, row, allocation in zip(orders, audit, batch["rows"], strict=True):
            if allocation["key"] != o.key:
                raise ValueError("capacity slot")
            row["capacity"] = {k: v for k, v in allocation.items() if k != "key"}
            if plans and (
                allocation["cash"] != o.shares
                or allocation["cash_used_fen"] != row["selection"]["frozen_fen"]
            ):
                raise ArithmeticError("selection differs from live capacity")
            if not allocation["cash"]:
                row["reject"] = allocation["reason"]
                continue
            oid = digest([self.day.date, *o.key[1:]])
            row["order_id"] = oid
            i = events.Intent(
                self.day.date,
                *o.stock,
                ns,
                o.event_id,
                o.model_id,
                o.side,
                oid,
                oid,
                "open",
                allocation["cash"],
                o.limit_fen / 100,
                allocation["mark_fen"] / 100,
                o.source_received_ns,
                o.feature_available_ns,
                o.fold,
                o.label_matured.isoformat(),
                o.source_sha256,
                o.sequence,
            )
            before = b.free_cash_rmb
            row["reject"] = self.send(i)
            if not row["reject"]:
                worst = (
                    i.qty * i.limit * (1 + b.buy_fee_rate)
                    if i.side == "buy"
                    else i.qty
                    * (
                        self.day.up[i.code] * (1 + b.buy_fee_rate)
                        - i.limit * (1 - b.sell_fee_rate)
                    )
                )
                if (
                    abs(before - b.free_cash_rmb - worst) > account.EPS
                    or worst > allocation["cash_used_fen"] / 100 + account.EPS
                ):
                    raise ValueError("reservation mismatch")

    def run(self, requests):
        base = {}
        for i in self.session.base:
            if i.kind != "base":
                raise ValueError("base orders only")
            base.setdefault(i.decision_ns, []).append(i)
        for ns in sorted(requests.keys() | base.keys() | set(self.session.flatten)):
            if not events.clock(ns) or ns == 0:
                raise ValueError("invalid decision clock")
            self.preempted.clear()
            self.advance(ns)
            quotes = self.session.quotes.get(ns, {})
            for q in quotes.values():
                sha(q.source_sha256)
                if not (
                    visible(q.received_ns, q.available_ns, ns)
                    and all(
                        type(x) is int and x > 0
                        for x in (
                            q.mark_fen,
                            q.buy_limit_fen,
                            q.sell_limit_fen,
                        )
                    )
                ):
                    raise ValueError("invalid quote units or future quote")
            if ns in self.session.flatten:
                self.close(ns, quotes)
            for i in sorted(base.get(ns, ()), key=lambda i: (i.sequence, i.order_id)):
                self.send(i)
            if ns in requests:
                self.open(ns, quotes, requests[ns])
        prepared = None
        if self.day.im is not None:
            self.advance(im.CUT)
            prepared = im.prepare(
                self.state, self.book, self.day.im, getattr(self.execute, "im", None)
            )
        self.advance(events.relay.DAY)
        state, metrics = account.finish(
            self.state, self.day, self.book, self.basis, self.rows, self.marks, prepared
        )
        if (
            state["shares"] != {c: q for c, q in self.held.items() if q}
            or state["legs"].keys() != self.proofs.keys()
        ):
            raise ValueError("inventory bridge")
        state["proofs"] = self.proofs
        return {
            "state": state,
            "metrics": metrics,
            "orders": self.rows,
            "intents": self.audit,
            "batches": self.batches,
            "budgets": self.budgets,
        }
