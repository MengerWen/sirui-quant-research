"""One live account, with sizing at decision time and fills behind the execution boundary."""

import math
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import date

from research.t0_index_alpha import capacity as cap
from research.t0_index_alpha.ledger import account, events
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
    new_executor: Callable[
        [], Callable[[events.Intent], events.Report | events.Tape | None]
    ]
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
    """Day-local request and position metadata, with all settlement owned by the queue."""

    def __init__(self, state, session, execute, index, *, passive=False):
        if type(passive) is not bool or (
            passive and getattr(execute, "active_only", False)
        ):
            raise ValueError("execution path")
        rates = (state["buy_fee"], state["sell_fee"])
        if getattr(execute, "fee_rates", rates) != rates:
            raise ValueError("executor fee rates")
        self.session = session
        self.day = session.day
        self.state = state
        self.index = index
        self.execute = execute
        self.passive = passive
        self.queue = events.SettlementQueue(
            state, self.day, im_execute=getattr(execute, "im", None)
        )
        self.held = dict(state["shares"])
        if self.day.actions:
            # Share conversions precede any intraday receipt.
            self.held = dict(account.begin(state, self.day).t0_settled_shares)
        # The full-balance exception uses settled shares including reservations.
        # Intraday buys are T+1 and cannot increase this balance.
        self.confirmed_old = self.held.copy()
        self.legs = {
            key: (leg["open_date"], leg["code"], leg["side"])
            for key, leg in state["legs"].items()
        }
        self.proofs = dict(state.get("proofs", {}))
        if self.proofs.keys() != self.legs.keys():
            raise ValueError("missing opening evidence")
        self.pending = {}
        self.parent = 0
        self.acknowledgements = []
        self.audit = []
        self.batches = []
        self.budgets = []
        self.preempted = {}

    def advance(self, until):
        updates = self.queue.advance(until)
        self.acknowledgements.extend(updates)
        changed = set()
        for update in updates:
            order = self.pending[update["order_id"]]
            changed.add(order.leg_id)
            if update["terminal"]:
                del self.pending[order.order_id]
            else:
                signed = update["qty"] if order.side == "buy" else -update["qty"]
                self.held[order.code] = self.held.get(order.code, 0) + signed
                if order.side == "sell":
                    self.confirmed_old[order.code] -= update["qty"]
                    if self.confirmed_old[order.code] < 0:
                        raise ArithmeticError("negative confirmed old shares")
        # An opening remainder can still fill after a partial exit. Retain its
        # provenance until both child orders are terminal and the leg is flat.
        for key in changed & self.legs.keys():
            view = self.queue.view(self.legs[key][1], key)
            if not (view["opening"] or view["closing"] or view["confirmed"]):
                del self.legs[key], self.proofs[key]
        return updates

    def _execute(self, i):
        result = self.execute(i)
        if result is not None:
            if not isinstance(result, (events.Report, events.Tape)):
                raise ValueError("expected child order receipt")
            if not i.passive and result.queue_proof:
                raise ValueError("passive evidence on active path")
            filled = result.fills if isinstance(result, events.Tape) else result.qty
            if i.passive and filled and not result.queue_proof.strip():
                raise ValueError("missing queue evidence")
        return result

    def send(self, i):
        self.advance(i.decision_ns)
        if i.kind == "open" and i.passive != self.passive:
            raise ValueError("wrong execution path")
        if i.passive and i.exchange != "XSHE":
            raise ValueError("unsupported passive exchange")
        result = self.queue.send(i, self._execute)
        if result["reject"]:
            return result["reject"]
        self.pending[i.order_id] = i
        if i.kind == "open":
            self.legs[i.leg_id] = (i.date, i.code, i.side)
            self.proofs[i.leg_id] = [i.fold, i.mature_day, i.source_hash]
        else:
            stock = (i.exchange, i.code)
            self.preempted[stock] = self.preempted.get(stock, 0) + i.qty * exact_units(
                i.limit, 100
            )
        return ""

    def close(self, ns, quotes):
        self.advance(ns)

        def priority(key):
            opened, code, side = self.legs[key]
            return (opened == self.day.date, code, side, key)

        for seq, leg_id in enumerate(sorted(self.legs, key=priority)):
            opened, code, entry_side = self.legs[leg_id]
            view = self.queue.view(code, leg_id)
            if view["closing"]:
                self.audit.append(
                    {
                        "kind": "flatten",
                        "leg_id": leg_id,
                        "decision_ns": ns,
                        "reject": "awaiting_ack",
                    }
                )
                continue
            if not view["closable"]:
                continue
            exchange = "XSHG" if code.startswith("6") else "XSHE"
            side = "sell" if entry_side == "buy" else "buy"
            kind = "repair" if opened < self.day.date else "close"
            q = quotes.get((exchange, code))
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
            # The queue has reserved this leg's cover. Its uncommitted "old"
            # excludes that cover and cannot be used for the full-balance test.
            balance = self.confirmed_old.get(code, 0)
            legal = events.legal_close_quantity(
                market=exchange,
                board=events.relay.infer_board(code),
                side=side,
                filled_shares=view["closable"],
                sellable_shares=balance,
            )
            if legal.residual_shares:
                reason = "lot"
                if legal.close_shares == legal.order_cap_shares:
                    reason = "order_cap"
                elif side == "sell" and legal.close_shares == balance:
                    reason = "insufficient_old_shares"
                self.audit.append(
                    {
                        "kind": kind,
                        "leg_id": leg_id,
                        "code": code,
                        "side": side,
                        "decision_ns": ns,
                        "closable": view["closable"],
                        "sellable_shares": balance,
                        "reject": reason,
                        "close_shares": legal.close_shares,
                        "residual_shares": legal.residual_shares,
                        "order_cap_shares": legal.order_cap_shares,
                        "legal_rule_note": legal.legal_rule_note,
                    }
                )
            if not legal.close_shares:
                continue
            fold, mature, source = self.proofs[leg_id]
            oid = digest([self.day.date, ns, leg_id, kind])
            i = events.Intent(
                self.day.date,
                exchange,
                code,
                ns,
                oid,
                "flatten",
                side,
                oid,
                leg_id,
                kind,
                legal.close_shares,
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
        self.advance(ns)
        funds = self.queue.view("", "")
        free_fen = max(0, math.floor((funds["free"] + account.EPS) * 100))
        buy, sell = self.state["buy_fee"], self.state["sell_fee"]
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
                {k: self.queue.view(k[1], "")["old"] for k in stocks},
                free_fen,
                round(self.state["nav"] * 100),
                exact_units(buy, cap.PPM),
                exact_units(sell, cap.PPM),
                {(code, side) for _, code, side in self.legs.values()}
                | {(i.code, i.side) for i in self.pending.values() if i.kind == "base"},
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
        sellable = {stock: self.queue.view(stock[1], "")["old"] for stock in held}
        marks = {k: (q.mark_fen, q.received_ns) for k, q in quotes.items()}
        if not held.keys() <= marks.keys():
            raise ValueError("missing visible holding mark")
        cash = math.fsum(
            [
                funds["free"],
                funds["frozen"],
                funds["reserve"],
                self.state["margin"],
                self.state["variation"],
            ]
        )
        nav = round(cash * 100) + sum(q * marks[k][0] for k, q in held.items())
        acc = cap.Account(
            self.index,
            at,
            nav,
            free_fen,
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
            buy_ppm=exact_units(buy, cap.PPM),
            sell_ppm=exact_units(sell, cap.PPM),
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
            if self.passive and o.stock[0] != "XSHE":
                row["reject"] = "unsupported_passive_exchange"
                continue
            self.parent += 1
            path = "P" if self.passive else "A"
            oid = f"{self.day.date}-{o.stock[0]}-{o.stock[1]}-{self.parent}{path}O"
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
                self.parent,
                self.passive,
            )
            before = self.queue.view(i.code, i.leg_id)["free"]
            row["reject"] = self.send(i)
            if not row["reject"]:
                worst = (
                    i.qty * i.limit * (1 + buy)
                    if i.side == "buy"
                    else i.qty
                    * (self.day.up[i.code] * (1 + buy) - i.limit * (1 - sell))
                )
                if (
                    abs(before - self.queue.view(i.code, i.leg_id)["free"] - worst)
                    > account.EPS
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
        self.advance(events.relay.DAY)
        state, metrics, rows = self.queue.finish()
        if self.pending:
            raise ValueError("pending orders at day end")
        if (
            state["shares"] != {c: q for c, q in self.held.items() if q}
            or state["legs"].keys() != self.proofs.keys()
        ):
            raise ValueError("inventory bridge")
        state["proofs"] = self.proofs
        return {
            "state": state,
            "metrics": metrics,
            "orders": rows,
            "acknowledgements": self.acknowledgements,
            "intents": self.audit,
            "batches": self.batches,
            "budgets": self.budgets,
        }
