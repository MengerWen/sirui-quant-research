"""Research-only agreement_flow_account_am_v1. No model or release evidence."""

import json
import math
from collections import defaultdict
from dataclasses import asdict, dataclass
from fractions import Fraction
from heapq import heappush
from pathlib import Path

from research.t0_index_alpha import capacity as cap
from research.t0_index_alpha.capacity import valuation
from research.t0_index_alpha.ledger import account, events, run

from . import agreement_feed as feed
from . import native_gate, score_feed, selector
from .agreement_feed import CUTS

NAME = "agreement_flow_account_am_v1"
LABEL = {
    "experiment": NAME,
    "research_only": True,
    "trading_eligible": False,
    "preopen_verified": False,
    "historical_capacity": None,
    "real_sellable": None,
    "feature_available_ns": None,
    "action_confirmed": None,
    "assumptions": [
        "previous_session_roster",
        "reference_prices_known",
        "one_second_budget",
        "initial_shares_settled",
        "unadjusted",
        "no_dividends",
        "no_hedge",
        "no_rebalance",
    ],
}


@dataclass(frozen=True)
class Terms:
    stock: tuple[str, str]
    side: str
    limit_fen: int
    upper_fen: int


@dataclass(frozen=True)
class Ticket:
    date: str
    exchange: str
    code: str
    decision_ns: int
    side: str
    order_id: str
    leg_id: str
    kind: str
    qty: int
    limit: float
    reference: float
    source_received_ns: int
    sequence: int
    passive: bool = False
    research_only: bool = True
    trading_eligible: bool = False


class ResearchQueue(events.SettlementQueue):
    """Freeze reserved tickets before opening the separate execution source."""

    def reserve(self, kind, b, side, qty, px, best, leg_id):
        ns = self._now
        code = b.code
        oid = f"{b.date}/{ns}/{kind}/{b.exchange}/{code}/{side}"
        if (
            oid in self._ids
            or ns not in CUTS
            or b.date != self._day.date
            or not 0 < b.received_ns <= ns - feed.SEC
            or qty <= 0
            or kind not in (("open", "repair") if ns == CUTS[0] else ("close",))
        ):
            raise ValueError("invalid research ticket")
        i = Ticket(
            b.date,
            b.exchange,
            code,
            ns,
            side,
            oid,
            leg_id or oid,
            kind,
            qty,
            px / 100,
            best / 100,
            b.received_ns,
            len(self._rows),
        )
        self._ids.add(oid)
        book = self._book
        ts = self._offset + ns
        group = self._entries if kind == "open" else self._exits
        row = dict(
            asdict(i),
            old_before=book.uncommitted_sellable_shares(code),
            free_before=book.free_cash_rmb,
            gross=0.0,
            matched=0.0,
            impact=0.0,
            fee=0.0,
            fee_1e7=0,
            confirmed_qty=0,
        )
        self._rows.append(row)
        reason = events.submit(book, i, ts, group, self._basis)
        row.update(reject=reason, free_after_send=book.free_cash_rmb)
        if reason:
            return None
        group.add(i.leg_id)
        self._physical.check(book, code, ts)
        if kind != "open":
            leg = book._open_legs[leg_id]
            row["allocation"] = [
                self._basis[leg_id] / leg.remaining_shares,
                leg.entry_avg_px,
            ]
        return i

    def schedule(self, i, tape, reason):
        row = self._rows[i.sequence]
        if row.get("observed_report") or row["order_id"] != i.order_id or row["reject"]:
            raise ValueError("unreserved or duplicate response")
        row.update(observed_report=True, post_reason=reason)
        parts, terminal, status = events._schedule(self._book, i, tape)

        def push(ns, phase, index, data):
            heappush(
                self._heap, (ns, phase, i.sequence, i.order_id, index, i, row, data)
            )

        for index, part in enumerate(parts):
            r, ev, release, units = part
            data = r, ev, units
            push(r.fill_ns, 0, index, data)
            push(release, 1, index, data)
        push(terminal, 2, 0, (tape, status))


def rank(audit):
    pools = defaultdict(list)
    for c, row in audit.items():
        if row["reason"] != "ok":
            row["reject"] = row["book_reason"] or row["reason"]
            continue
        side = "buy" if row["strength"] > 0 else "sell"
        exchange = "XSHG" if c.startswith("6") else "XSHE"
        row.update(side=side, exchange=exchange)
        pools[exchange, side].append(c)
    selected = []
    for codes in pools.values():
        n = len(codes)
        for i, c in enumerate(
            sorted(codes, key=lambda c: (-abs(audit[c]["strength"]), c)), 1
        ):
            row = audit[c]
            tier = (
                "head"
                if i <= (2 * n + 99) // 100
                else "tail"
                if i <= (5 * n + 99) // 100
                else "outside"
            )
            row.update(rank=i, pool=n, tier=tier, reject="")
            if tier == "outside":
                row["reject"] = "not_selected"
            else:
                selected.append((tier, Fraction(i, n), row["side"], row["exchange"], c))
    return [item[-1] for item in sorted(selected)]


def terms(market, b, side):
    if b is None or b.code not in market.up:
        return None
    upper = round(market.up[b.code] * 100)
    lower = round(market.down[b.code] * 100)
    levels = b.asks if side == "buy" else b.bids
    best = levels[0][0]
    if not lower <= best <= upper:
        return None
    px = min(upper, best + 1) if side == "buy" else max(lower, best - 1)
    depth = 0
    for p, n in levels:
        if not n or not min(px, best) <= p <= max(px, best):
            break
        depth += n
    return Terms((b.exchange, b.code), side, px, upper), best, depth


def exits(q, market, legs, books, ns):
    pending = []
    audit = []
    for key, (c, entry) in sorted(legs.items()):
        view = q.view(c, key)
        if not view["closable"]:
            continue
        side = "sell" if entry == "buy" else "buy"
        kind = "repair" if ns == CUTS[0] else "close"
        row = {"kind": kind, "leg_id": key, "code": c, "closable": view["closable"]}
        audit.append(row)
        quote = terms(market, books.get(c), side)
        if not quote:
            row.update(
                reject="missing_reference_or_depth",
                planned=0,
                residual=view["closable"],
            )
            continue
        t, best, depth = quote
        # Only morning openings precede the exit. Same-day buys are T+1.
        old = q._state["shares"].get(c, 0)
        legal = events.legal_close_quantity(
            market=t.stock[0],
            board=events.relay.infer_board(c),
            side=side,
            filled_shares=min(depth, view["closable"]),
            sellable_shares=old,
        )
        row.update(
            depth=depth,
            planned=legal.close_shares,
            residual=view["closable"] - legal.close_shares,
            rule=legal.legal_rule_note,
            reject="lot"
            if legal.residual_shares
            else "depth"
            if depth < view["closable"]
            else "",
        )
        if legal.close_shares:
            ticket = q.reserve(
                kind, books[c], side, legal.close_shares, t.limit_fen, best, key
            )
            if ticket:
                pending.append(ticket)
    return audit, pending


def opening(q, market, audit, books, blocked, *, ranked=None, reserve_tiers=False):
    tiers = {"head": [], "tail": []}
    old, limits = {}, {}
    for c in rank(audit) if ranked is None else ranked:
        r = audit[c]
        # Keep the locked percentile slot in the equal cash split even if
        # the account has no cover. Only refill redistributes its slack.
        tier = tiers[r["tier"]]
        tier.append(None)
        if r["book_reason"]:
            r["reject"] = r["book_reason"]
            continue
        if c in blocked:
            r["reject"] = "carry"
            continue
        view = q.view(c, "")
        if not view["old"]:
            r["reject"] = "no_old"
            continue
        quote = terms(market, books[c], r["side"])
        if not quote:
            r["reject"] = "missing_reference_or_depth"
            continue
        t, best, depth = quote
        old[t.stock] = view["old"]
        limits[t.stock] = depth * t.limit_fen
        maximum = cap._lot(t.stock, min(depth, view["old"]))
        r.update(
            old=view["old"],
            depth=depth,
            best_fen=best,
            limit_fen=t.limit_fen,
            maximum=maximum,
        )
        if maximum:
            tier[-1] = selector.Slot(t, maximum, 90, 590)
        else:
            r["reject"] = "lot"
    free = max(0, math.floor(q.view("", "")["free"] * 100))
    nav = math.floor(q._state["nav"] * 100)
    budget = min(nav * 3 // 100, free)
    used = allocated = 0
    pending = []
    for tier_name, slots in tiers.items():
        available = min(
            budget - (allocated if reserve_tiers else used),
            sum(s.cash(s.maximum) for s in slots if s),
        )
        allocated += available
        if ranked is not None and slots:
            for c in ranked:
                r = audit[c]
                if r["tier"] == tier_name:
                    r["slot_budget_fen"] = available // len(slots)
                    r["tier_budget_fen"] = available
        initial, final, spent = selector.split(
            slots, available, not reserve_tiers, old, limits
        )
        used += spent
        for s, first, n in zip(slots, initial, final, strict=True):
            if not s:
                continue
            t = s.order
            c = t.stock[1]
            r = audit[c]
            r.update(initial=first, added=n - first, planned=n, frozen_fen=s.cash(n))
            if not n:
                r["reject"] = "cash"
                continue
            ticket = q.reserve(
                "open", books[c], t.side, n, t.limit_fen, r["best_fen"], None
            )
            if ticket:
                pending.append(ticket)
            else:
                r["reject"] = q._rows[-1]["reject"]
    if used > budget:
        raise ArithmeticError("cash cap")
    return {
        "free_fen": free,
        "nav_fen": nav,
        "budget_fen": budget,
        "used_fen": used,
    }, pending


def finish_accounts(queues):
    result = {}
    for name, queue in queues.items():
        state, m, orders = queue.finish()
        native_gate.check({"orders": orders})
        for kind in ("open", "repair", "close"):
            rows = [r for r in orders if r["kind"] == kind and not r["reject"]]
            m[kind] = {
                "submitted": len(rows),
                "requested": sum(r["qty"] for r in rows),
                "filled": sum(r["confirmed_qty"] for r in rows),
                "cancelled": sum(r["cancelled"] for r in rows),
                "gross": math.fsum(r["gross"] for r in rows),
                "fees": math.fsum(r["fee"] for r in rows),
            }
        m["remaining_shares"] = sum(
            v["remaining_shares"] for v in state["legs"].values()
        )
        result[name] = {"state": state, "metrics": m, "orders": orders}
    return result


def source(inputs, read_pre, read_post, injected):
    if isinstance(inputs, score_feed.BoundInputs):
        if read_pre is not None or read_post is not None:
            raise ValueError("unsigned reader mode")
        if set(inputs.pair_pins) != set(feed.DAYS) or set(inputs.usable_pins) != set(
            feed.DAYS
        ):
            raise ValueError("four signed pairs required")
        api = score_feed.readers(inputs, injected)
        return inputs.market, api, api.pair.read_pre, api.pair.read_post
    if inputs.synthetic is not True or injected is not None:
        raise ValueError("snapshot mode requires external pair and roster pins")
    if not callable(read_pre) or not callable(read_post):
        raise TypeError("both synthetic readers required")
    return inputs, None, read_pre, read_post


def evaluate(
    src,
    engine,
    states,
    day,
    pins,
    previous,
    init,
    seed,
    read_pre=None,
    read_post=None,
    *,
    injected=None,
):
    date = day.isoformat()
    inputs = src
    src, api, read_pre, read_post = source(inputs, read_pre, read_post, injected)
    if src.pins(date) != pins:
        raise ValueError("daily source mismatch")
    if api is not None:
        codes, usable, market, proof = score_feed.verify(inputs, api, day, init)
    else:
        codes, market = feed.reference(src, day, pins, init)
        usable = cap.usable_codes(day, codes)
        if not init.keys() <= set(usable):
            raise ValueError("missing inventory")
        proof = {"synthetic_only": True, "raw": len(codes), "valid": len(usable)}
    off = events.SettlementQueue(states["off"], market, enabled=False)
    q = ResearchQueue(states["on"], market)
    legs = {k: (v["code"], v["side"]) for k, v in states["on"]["legs"].items()}
    pre = iter(read_pre(src.feed_root, date, pins["pre"]))
    post = None
    cuts = []
    updates = []
    for ns in CUTS:
        updates.extend(q.advance(ns))
        audit, books = feed.snapshot(
            score_feed.bound_batch(api, day, ns, codes, usable, pre)
        )
        exit_audit, pending = exits(q, market, legs, books, ns)
        budget = None
        if ns == CUTS[0]:
            budget, opens = opening(
                q, market, audit, books, {c for c, _ in legs.values()}
            )
            pending.extend(opens)
            legs = {i.leg_id: (i.code, i.side) for i in opens}
        frozen = [asdict(i) for i in pending]
        cut = {
            "decision_ns": ns,
            "cutoff_ns": ns - feed.SEC,
            "pre": audit,
            "exits": exit_audit,
            "budget": budget,
            "submitted": frozen,
            "submitted_sha256": run.digest(frozen),
        }
        if post is None:
            post = iter(read_post(src.feed_root, date, pins["post"]))
        reports, frames = feed.candidates(
            score_feed.bound_batch(api, day, ns, codes, usable, post),
            {i.code for i in pending},
        )
        cut["post"] = reports
        cut["excluded_clocks"] = {
            reason: sum(x["book_reason"] == reason for x in audit.values())
            + sum(x == reason for x in reports.values())
            for reason in ("missing_clock", "invalid_clock")
        }
        cuts.append(cut)
        # Disjoint 3..6 second windows. Only this cut's immutable frames are visible.
        executor = engine.day(date, lambda d, m, c, frames=frames: frames.get(c, ()))()
        for ticket in pending:
            q.schedule(ticket, executor.research(ticket), reports[ticket.code])
    if any((has_extra(pre), has_extra(post))):
        raise ValueError("extra feed rows")
    updates.extend(q.advance(events.relay.DAY))
    expected = feed.mark(src, day, pins, previous, init, market, round(seed.cash * 100))
    result = finish_accounts({"off": off, "on": q})
    baseline = result["off"]["state"]
    if (
        round(baseline["nav"] * 100) != expected
        or baseline["shares"] != seed.shares
        or baseline["free"] != seed.cash
        or baseline["legs"]
    ):
        raise ArithmeticError("fixed-share baseline")
    a, b = (result[k]["metrics"] for k in ("on", "off"))
    return {
        "verification": proof,
        "cuts": cuts,
        "updates": updates,
        "accounts": result,
        "off_nav_fen": expected,
        "increment_bp": a["daily_total_net_bp"] - b["daily_total_net_bp"],
        "cumulative_increment_bp": (a["close_nav"] - b["close_nav"])
        * 1e4
        / account.CAPITAL,
    }


def has_extra(rows):
    sentinel = object()
    return next(rows, sentinel) is not sentinel


def diagnose(src, root, engine, *, read_pre=None, read_post=None, injected=None):
    """External daily pins plus independent signed readers. Publish only complete days."""
    inputs = src
    src, api, _, _ = source(inputs, read_pre, read_post, injected)
    if set(src.days) != set(feed.DAYS):
        raise ValueError("four signed dates required")
    root = Path(root).resolve()
    roots = [src.valuation_root, src.roster_root, src.feed_root]
    if api:
        roots.append(inputs.usable_root)
    if any(root.is_relative_to(p.resolve()) for p in roots):
        raise ValueError("read-only input partition")
    root.mkdir(parents=True, exist_ok=True)
    init, seed = feed.initialize(src)
    states = {name: account.initial(seed) for name in ("on", "off")}
    previous = src.initial_sha256
    manifest = native_gate.manifest()
    reader = api.pair.reader_revision() if api else "synthetic_only"
    revision = run.digest([manifest, reader])
    chain = run.digest([LABEL, src.synthetic, revision, engine.binary_sha256, previous])
    summaries = []
    replayed = []
    for day in valuation.DECISIONS:
        date = day.isoformat()
        pins = src.pins(date)
        external = (
            {"pair": inputs.pair_pins[date], "usable": inputs.usable_pins[date]}
            if api
            else None
        )
        identity = run.digest([chain, date, pins, external])
        path = root / (date + ".json")
        if path.is_symlink():
            raise ValueError("indirect checkpoint")
        if not path.exists():
            body = evaluate(
                inputs,
                engine,
                states,
                day,
                pins,
                previous,
                init,
                seed,
                read_pre,
                read_post,
                injected=injected,
            )
            body.update(
                LABEL,
                external=external,
                date=date,
                identity=identity,
                pins=pins,
                synthetic=src.synthetic,
                roster_scope=feed.prior.SCOPE,
                prior_date=feed.prior.PRIOR[date],
            )
            run.publish(path, body)
            replayed.append(date)
        signed = json.loads(path.read_bytes(), object_pairs_hook=feed.prior.unique)
        body = signed["body"]
        if (
            body["identity"] != identity
            or body["date"] != date
            or body["synthetic"] is not src.synthetic
            or body["external"] != external
            or body["pins"] != pins
            or signed["sha256"] != run.digest(body)
        ):
            raise ValueError("checkpoint or external pins")
        if (
            api
            and date not in replayed
            and body["verification"] != score_feed.verify(inputs, api, day, init)[-1]
        ):
            raise ValueError("checkpoint verification")
        chain = signed["sha256"]
        previous = pins["end"]
        states = {k: a["state"] for k, a in body["accounts"].items()}
        summaries.append(
            dict(
                date=date,
                sha256=chain,
                off_nav_fen=body["off_nav_fen"],
                increment_bp=body["increment_bp"],
                cumulative_increment_bp=body["cumulative_increment_bp"],
                **{k: a["metrics"] for k, a in body["accounts"].items()},
            )
        )
    receipt = dict(
        LABEL,
        days=summaries,
        synthetic=src.synthetic,
        revision=revision,
        source_manifest=manifest,
        reader_sha256=reader,
        initial_sha256=src.initial_sha256,
        binary_sha256=engine.binary_sha256,
    )
    run.publish(root / "receipt.json", receipt)
    return receipt, replayed
