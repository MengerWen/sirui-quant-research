"""Offline calls with a verified W29 day plan and separate pre-decision evidence."""

import math
import re
from datetime import date

from . import inventory_rank as inv
from .frozen_rank import fingerprint, require

D = 34505 * 10**9  # ns since Shanghai midnight, 09:35:05
SELL = 5.9e-4
VERSION = "xshe-net-cost-v1"


def proxy_bp(proof, day, code):
    """Unchanged top of book on both legs. Missing proof leaves a hole."""
    if not proof:
        return None
    require(proof["day"] == day and proof["code"] == code, "pre key")
    clocks = [proof.get(k) for k in ("event_ns", "receive_ns", "done_ns")]
    if not all(type(x) is int for x in clocks):
        return None
    event, received, done = clocks
    bid, ask = proof.get("bid_fen"), proof.get("ask_fen")
    if not (
        proof.get("source") == "XSHE_unadjusted_L1"
        and 0 < event <= received <= done <= D
        and type(bid) is type(ask) is int
        and 0 < bid <= ask
    ):
        return None
    return 1e4 * (1 + inv.w.BUY - (1 - SELL) * bid / ask)


def paired(left, right):
    """One day, both boards. Only shrink. Empty pairs have no contrast."""
    a, b = (math.fsum(m.values()) for m in (left, right))
    common = min(a, b)
    if not common:
        return None
    answer = [
        {c: x * (common / p) for c, x in m.items()} for m, p in ((left, a), (right, b))
    ]
    for m in answer:
        inv.near(math.fsum(m.values()), common)
    return answer


def controls(plan, scope, arm, budget, method, scores, evidence):
    """From a pre-verified in-memory slice. No file I/O and no outcome inputs.

    Scores use restored bp. The caller authenticates source manifests before
    passing this day. Results are conditional allocations for engineering only.
    """
    day, prior = plan["date"], plan["prior"]
    require(
        "2024-07-01" <= day <= "2025-09-30"
        and date.fromisoformat(day).isoformat() == day
        and "2024-06-28" <= prior < day
        and date.fromisoformat(prior).isoformat() == prior
        and scope in inv.e.SCOPES
        and arm in inv.f.NEW
        and budget in inv.CASH
        and method in ("market2", "fill"),
        "slice",
    )
    require(
        (scores["day"], scores["arm"], scores["unit"]) == (day, arm, "bp")
        and evidence["day"] == day
        and evidence["weight_day"] == prior,
        "axis",
    )
    cap = plan["cap"]
    book = plan["arms"][scope + "/" + arm]
    gross = book["budgets"][str(budget)][method]["money"]
    inv.near(
        math.fsum(gross.values()) * (1 + inv.w.BUY)
        + book["budgets"][str(budget)][method]["idle"],
        budget,
    )
    require(all(0 < v <= cap[c] <= inv.x.AMOUNT for c, v in gross.items()), "amount")
    feature, prediction, release = (
        scores.get("max_input_received_ns"),
        scores.get("prediction_done_ns"),
        evidence.get("weights_available_ns"),
    )
    if not (
        all(type(t) is int for t in (feature, prediction, release))
        and 0 < feature <= D
        and scores.get("feature_available_ns") == D
        and prediction == D
        and evidence.get("ranking_done_ns") == D
        and 0 <= release <= D
        and scores.get("causal_pool") is True
    ):
        return {"status": "unproven", "gross": gross, "orders": None}
    return ranked_orders(
        plan,
        scope,
        arm,
        budget,
        method,
        scores["values"],
        lambda c: proxy_bp(evidence["quotes"].get(c), day, c),
    )


def ranked_orders(plan, scope, arm, budget, method, alpha, cost_for):
    """Pure allocation kernel. Callers own the separate timing and evidence checks."""
    day = plan["date"]
    cap = plan["cap"]
    book = plan["arms"][scope + "/" + arm]
    gross = book["budgets"][str(budget)][method]["money"]
    cost, selected, holes, by_board = {}, [], [], {}
    for board in inv.f.BOARDS:
        pool = book["boards"][board]["pool"]
        require(
            all(
                re.fullmatch(board + "[0-9]{4}", c) and math.isfinite(alpha[c])
                for c in pool
            )
            and len(pool) == len(set(pool))
            and pool == sorted(pool, key=lambda c: (-alpha[c], c)),
            "gross order",
        )
        live = [c for c in pool if c in cap]
        head = [c for c in live if c in gross]
        require(
            head == live[: len(head)] and all(0 < cap[c] <= inv.x.AMOUNT for c in live),
            "positive prefix",
        )
        for c in live:
            cost[c] = cost_for(c)
            require(cost[c] is None or math.isfinite(cost[c]), "invalid cost")
        # Reserve unproven original slots. Never replace them with the next name.
        missing = [c for c in head if cost[c] is None]
        known = [c for c in live if cost[c] is not None]
        order = sorted(known, key=lambda c: (cost[c] - alpha[c], c))
        pick = order[: len(head) - len(missing)]
        holes.extend(missing)
        selected.extend(pick)
        by_board[board] = {
            "slots": len(head),
            "missing_head": len(missing),
            "missing_pool": len(live) - len(known),
            "known_slots": len(pick),
        }
    require(
        len(gross) == len(selected) + len(holes) and gross.keys() <= cost.keys(),
        "seat identity",
    )
    base = {c: v for c, v in gross.items() if c not in holes}
    # No recycling of the missing allocation or increase in gross exposure.
    net = inv.allocate(selected, cap, budget)["money"]
    same = paired(base, net)
    if same:
        net = same[1]
    skip = (
        {c: v for c, v in base.items() if alpha[c] > cost[c]}
        if arm.endswith("_absolute_bp")
        else None
    )
    orders = {"gross": gross, "covered_gross": base, "net_rank": net, "skip": skip}
    return {
        "status": "conditional",
        "version": VERSION,
        "date": day,
        "scope": scope,
        "arm": arm,
        "method": method,
        "budget": budget,
        "board": by_board,
        "holes": holes,
        "displaced": sorted(base.keys() - net.keys()),
        "added": sorted(net.keys() - base.keys()),
        "zero": {k: not m for k, m in orders.items() if m is not None},
        "idle": {
            k: budget - math.fsum(m.values()) * (1 + inv.w.BUY)
            for k, m in orders.items()
            if m is not None
        },
        "orders": orders,
        "orders_sha256": fingerprint(orders),
        "equal_rank": same,
        "equal_skip": paired(base, skip) if skip is not None else None,
        "quote_missing": sum(v is None for v in cost.values()),
        "tradable": False,
    }


W29_LOCK = "756a70583e7389a38266d31623ed45ada20b276098b3cdc7af90b2e1882fb692"


def signed_day(root, day, scope, arm, budget, method, scores, evidence, pins):
    """Read one frozen plan only. Input digests come from independent sign-off."""
    from pathlib import Path

    require(
        "2024-07-01" <= day <= "2025-09-30"
        and date.fromisoformat(day).isoformat() == day,
        "date",
    )
    require(
        pins == {"scores": fingerprint(scores), "evidence": fingerprint(evidence)},
        "pre proof digest",
    )
    root = Path(root)
    require(root.is_absolute() and root.resolve() == root, "root")
    lock = inv.oof._load(root / "lock.json", W29_LOCK)["data"]
    require(lock["version"] == inv.VERSION and day in lock["days"], "not signed")
    source = lock["days"][day]
    plan = inv.oof._load(root / "plans" / (day + ".json"), source)["data"]
    require(plan["date"] == day, "wrong plan")
    result = controls(plan, scope, arm, budget, method, scores, evidence)
    return dict(result, plan_sha256=source, pre_sha256=pins)
