"""Freeze the opportunity set before consulting any account or execution data."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from research.t0_index_alpha import capacity as cap

from .signals import Signal, visible


@dataclass(frozen=True)
class HeadFirst:
    """Fixed D5 percentages. Disable refill for the original priority2 comparison."""

    refill: bool = True


@dataclass(frozen=True)
class Ranking:
    policy: HeadFirst
    signals: tuple[Signal, ...]
    audit: dict


def scope(s):
    return s.arm not in ("D", "B") or (
        s.exchange == "XSHE"
        and s.side == "buy"
        and s.event_id in ("open", "open_093505")
    )


def rank(policy, group, ids):
    """One row per event, one percentile slot per stock and direction at this time."""
    if type(policy.refill) is not bool:
        raise ValueError("refill flag")
    groups = defaultdict(list)
    audit = {}
    for s in group:
        stock = (s.exchange, s.code)
        cap._exchange_stock(stock, date.fromisoformat(s.date))
        row = audit[s.key] = {"scope": scope(s), "reason": ""}
        if not row["scope"]:
            row["reason"] = "outside_scope"
        elif s.status != "ok":
            row["reason"] = s.status
        else:
            s.require_visible(s.decision_ns)
            if ids is not None and (
                stock not in ids or type(ids[stock]) is not int or ids[stock] < 0
            ):
                raise ValueError("missing frozen stock id")
            row["tie_id"] = ids[stock] if ids is not None else s.code
            groups[s.exchange, s.side].append(s)

    def key(s):
        # Direction is already encoded in the training label. Do not negate sell scores.
        flow = s.arm == "F" and s.model_id.startswith("F_depth_flow_")
        return (flow and s.residual <= 0, -s.score, audit[s.key]["tie_id"], s.key)

    for pool in groups.values():
        unique = {}
        for s in sorted(pool, key=key):
            if s.code in unique:
                audit[s.key]["reason"] = "same_stock_event"
            else:
                unique[s.code] = s
        n = len(unique)
        if len({audit[s.key]["tie_id"] for s in unique.values()}) != n:
            raise ValueError("ambiguous stock id")
        for i, s in enumerate(unique.values(), 1):
            tier = (
                "head"
                if i <= (2 * n + 99) // 100
                else "tail"
                if i <= (5 * n + 99) // 100
                else "outside"
            )
            row = audit[s.key]
            row.update(rank=i, pool=n, tier=tier)
            if key(s)[0]:
                row["reason"] = "no_concordance"
            elif tier == "outside":
                row["reason"] = "not_selected"

    def priority(s):
        row = audit[s.key]
        return (
            bool(row["reason"]),
            row.get("tier") != "head",
            Fraction(row.get("rank", 1), row.get("pool", 1)),
            s.side,
            s.exchange,
            s.key,
        )

    return Ranking(policy, tuple(sorted(group, key=priority)), audit)


@dataclass(frozen=True)
class Slot:
    order: cap.Intent
    maximum: int
    buy: int
    sell: int

    def cash(self, n):
        o = self.order
        return cap._cash_terms(
            o.side, n * o.limit_fen, n * o.upper_fen, self.buy, self.sell
        )[0]

    def fit(self, budget):
        return cap._fund(self.order, self.maximum, budget, self.buy, self.sell)[0]


def split(slots, budget, refill, old, limits):
    """Equal initial cash per slot. Round-robin uses only pre-send slack."""
    if not slots:
        return [], [], 0

    def remaining(slot):
        stock = slot.order.stock
        return min(old[stock], limits[stock] // slot.order.limit_fen)

    def pledge(slot, n):
        stock = slot.order.stock
        old[stock] -= n
        limits[stock] -= n * slot.order.limit_fen

    initial = []
    for slot in slots:
        n = 0
        if slot:
            n = cap._lot(
                slot.order.stock, min(remaining(slot), slot.fit(budget // len(slots)))
            )
            pledge(slot, n)
        initial.append(n)
    final = initial.copy()
    spent = sum(slot.cash(n) for slot, n in zip(slots, final, strict=True) if slot)
    if refill:
        while spent < budget:
            changed = False
            for j, slot in enumerate(slots):
                n = final[j]
                if not slot or n >= slot.maximum:
                    continue
                step = (
                    (1 if n else 200) if cap._board(slot.order.stock) == "star" else 100
                )
                cost = slot.cash(n + step) - slot.cash(n)
                if (
                    step <= remaining(slot)
                    and n + step <= slot.maximum
                    and spent + cost <= budget
                ):
                    pledge(slot, step)
                    final[j] += step
                    spent += cost
                    changed = True
            if not changed:
                break
    return initial, final, spent


def checked_release(index, at, releases):
    release = cap.known_weights(index, at, releases)
    if release and (release.published[1] <= 0 or release.received[1] <= 0):
        raise ValueError("missing release clock")
    return release


def allocate(
    ranking,
    day,
    ns,
    quotes,
    index,
    releases,
    sellable,
    free_fen,
    nav_fen,
    buy,
    sell,
    locked,
    carry,
    preempted=None,
):
    """Return (signal, shares) and audit. No quote, depth, result or order is fetched by this function."""
    at = (date.fromisoformat(day.date), ns)
    release = checked_release(index, at, releases)
    weights = cap._weights_at(release, at[0]) if release else {}
    audit = {k: dict(v) for k, v in ranking.audit.items()}
    slots = {"head": [], "tail": []}
    old = dict(sellable)
    limits = {}
    for seq, s in enumerate(ranking.signals):
        row = audit[s.key]
        if row["reason"]:
            continue
        s.require_visible(ns)
        stock = (s.exchange, s.code)
        q = quotes.get(stock)
        reason = ""
        upper = round(day.up[s.code] * 100) if s.code in day.up else None
        maximum = 0
        if not release:
            reason = "missing_release"
        elif stock not in weights:
            reason = "outside_index"
        elif not q or upper is None:
            reason = "missing_quote_or_limits"
        elif not visible(q.received_ns, q.available_ns, ns):
            raise ValueError("invalid quote clock")
        elif q.tradable is not True:
            reason = "not_tradable"
        elif not day.down[s.code] <= q.limit(s.side) / 100 <= day.up[s.code]:
            reason = "price_limit"
        elif (s.code, s.side) in locked or s.code in carry:
            reason = "active_or_carry"
        elif q.history_fen is None or q.depth_fen is None:
            reason = "missing_pretrade_capacity"
        else:
            if not all(type(x) is int and x >= 0 for x in (q.history_fen, q.depth_fen)):
                raise ValueError("invalid capacity units")
            amount = limits.setdefault(
                stock,
                max(
                    0, min(q.history_fen, q.depth_fen) - (preempted or {}).get(stock, 0)
                ),
            )
            px = q.limit(s.side)
            maximum = cap._lot(stock, min(old.get(stock, 0), amount // px))
            row.update(
                history_fen=q.history_fen,
                depth_fen=q.depth_fen,
                old=old.get(stock, 0),
                capacity_left_fen=amount,
                limit_fen=px,
                upper_fen=upper,
            )
            if not maximum:
                reason = (
                    "inventory_or_lot"
                    if old.get(stock, 0) * px <= amount
                    else "history_or_depth"
                )
        row.update(reason=reason, maximum=maximum)
        if not maximum:
            # Zero slots still count in the original equal allocation.
            slots[row["tier"]].append((s, None))
            continue
        order = cap.Intent(
            at,
            stock,
            s.event_id,
            s.model_id,
            s.side,
            seq,
            maximum,
            px,
            upper,
            s.source_received_ns,
            s.feature_available_ns,
            str(s.fold),
            date.fromisoformat(s.mature_max),
            date.fromisoformat(s.test_start),
            s.source_sha256,
            True,
        )
        slots[row["tier"]].append((s, Slot(order, maximum, buy, sell)))

    def total(tier):
        return sum(slot.cash(slot.maximum) for _, slot in slots[tier] if slot)

    budget = min(nav_fen * 3 // 100, free_fen, total("head") + total("tail"))
    protected = min(budget, total("head"))
    summary = {
        "budget_fen": budget,
        "protected_fen": protected,
        "free_fen": free_fen,
        "nav_fen": nav_fen,
        "release_sha256": release.source_sha256 if release else None,
    }
    used = 0
    base_old, base_limits = old.copy(), limits.copy()
    for tier in ("head", "tail"):
        pairs = slots[tier]
        available = (
            protected
            if tier == "head"
            else budget - (used if ranking.policy.refill else protected)
        )
        baseline = protected if tier == "head" else budget - protected
        group = [slot for _, slot in pairs]
        _, raw, _ = split(group, baseline, False, base_old, base_limits)
        initial, final, spent = split(
            group, available, ranking.policy.refill, old, limits
        )
        for (s, slot), first, last, orig in zip(
            pairs, initial, final, raw, strict=True
        ):
            row = audit[s.key]
            row.update(
                priority2=orig,
                initial=first,
                added=last - first,
                planned=last,
                frozen_fen=slot.cash(last) if slot else 0,
            )
            if not last and not row["reason"]:
                row["reason"] = (
                    "shared_inventory_or_depth"
                    if slot
                    and not cap._lot(
                        slot.order.stock,
                        min(
                            old[slot.order.stock],
                            limits[slot.order.stock] // slot.order.limit_fen,
                        ),
                    )
                    else "budget_or_lot"
                )
        summary[tier + "_spent_fen"] = spent
        used += spent
    if used > budget:
        raise ArithmeticError("batch over-reserved")
    summary["unallocated_fen"] = budget - used
    return (
        [(s, audit[s.key].get("planned", 0)) for s in ranking.signals],
        audit,
        summary,
    )
