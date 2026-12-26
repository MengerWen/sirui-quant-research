"""Fixed D4b vs candidate T on the same four-day, buy-first XSHE opportunity set."""

import json
import math
from collections import Counter
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

from research.t0_index_alpha.capacity import valuation
from research.t0_index_alpha.ledger import account, events, run
from research.t0_wave4_joint_oof import continuous_sizing

from . import agreement as am
from . import agreement_feed as feed
from . import native_gate
from . import score_feed as scores

LABEL = dict(
    am.LABEL,
    experiment="score-v1-d4b-am",
    contract_sha256=scores.CONTRACT,
    historical_diagnostic=True,
    member_availability_verified=False,
    suspension_verified=False,
    settlement_verified=False,
    prediction_time_proven=False,
    trial_count_ledger=20,
    bh_fdr_screening_ledger=471,
)
PAIRS = {"new_off": ("T", "off"), "old_off": ("D", "off"), "new_old": ("T", "D")}


def bridge(a, b):
    """Separate unequal opening equity from unequal returns. Flows never count as profit."""

    def leg(m):
        prior, close, flow = (
            Decimal(str(m[k])) for k in ("prev_nav", "close_nav", "net_external_flow")
        )
        pnl = close - prior - flow
        return prior, pnl, pnl / prior, flow

    x, p, r, f = leg(a)
    y, q, s, g = leg(b)
    alpha = x * (r - s)
    scale = (x - y) * s
    diff = p - q
    if abs(alpha + scale - diff) > Decimal("0.000001"):
        raise ArithmeticError("NAV bridge")
    # Allocate the cent-rounding remainder to the second term and retain both raw values.
    fen = round(100 * diff)
    first = round(100 * alpha)
    return {
        "net_rmb": float(diff),
        "fixed_bp": float(diff / 10000),
        "left_prev_bp": float(10000 * r),
        "right_prev_bp": float(10000 * s),
        "return_diff_bp": float(10000 * (r - s)),
        "return_effect_rmb": float(alpha),
        "capital_effect_rmb": float(scale),
        "external_flow_diff_rmb": float(f - g),
        "net_fen": fen,
        "return_effect_fen": first,
        "capital_effect_fen": fen - first,
        "rounding_fen": fen - first - round(100 * scale),
    }


def decide(states, native):
    available = {k for k in ("D", "T") if k in states and native[k]}
    shared = native["D"] & native["T"]
    if len(available) == 2:
        if not shared:
            return {}, {"D": "no_common_pool", "T": "no_common_pool"}
        return {"D": shared, "T": shared}, {}
    return (
        {k: native[k] for k in sorted(available)},
        {
            k: "prior_gap" if k not in states else "no_available_score"
            for k in ("D", "T")
            if k not in available
        },
    )


def observe(api, d, ns, parent, usable, stream):
    raw = feed.batch(stream, d.isoformat(), ns, parent)
    bounded = api.roster.bind_batch(d, parent, ns, raw)
    # Bind the actual returned order independently of the parent reader.
    return feed.snapshot(feed.batch(iter(bounded), d.isoformat(), ns, usable))


def settle(
    src, api, engine, d, states, init, seed, previous, verified, rows, pools, ranking
):
    """Only pre-cut rows and the ex-ante pool enter the ranking function."""
    day = d.isoformat()
    pins = src.pins(day)
    parent, usable, market, _ = verified
    queues = {}
    if "off" in states:
        queues["off"] = events.SettlementQueue(states["off"], market, enabled=False)
    legs = {}
    for name in pools:
        queues[name] = am.ResearchQueue(states[name], market)
        legs[name] = {
            k: (v["code"], v["side"]) for k, v in states[name]["legs"].items()
        }
    pre = iter(api.pair.read_pre(src.feed_root, day, pins["pre"]))
    post = None
    cuts = []
    trace = {k: [] for k in pools}
    for ns in feed.CUTS:
        quotes, books = observe(api, d, ns, parent, usable, pre)
        cut = {"decision_ns": ns, "plans": {}, "quotes": quotes}
        pending = {}
        for name, pool in pools.items():
            q = queues[name]
            trace[name].extend(q.advance(ns))
            exit_audit, tickets = am.exits(q, market, legs[name], books, ns)
            plan = cut["plans"][name] = {"exits": exit_audit}
            if ns == feed.CUTS[0]:
                audit, ranked, boards = ranking(rows, pool, name, quotes)
                budget, entries = am.opening(
                    q,
                    market,
                    audit,
                    books,
                    {c for c, _ in legs[name].values()},
                    ranked=ranked,
                )
                plan.update(ranking=audit, boards=boards, budget=budget)
                tickets.extend(entries)
                legs[name] = {i.leg_id: (i.code, i.side) for i in entries}
            pending[name] = tickets
            plan["submitted"] = [asdict(i) for i in tickets]
            plan["submitted_sha256"] = run.digest(plan["submitted"])
        if post is None:
            post = iter(api.pair.read_post(src.feed_root, day, pins["post"]))
        wanted = {i.code for tickets in pending.values() for i in tickets}
        outcomes, frames = feed.candidates(feed.batch(post, day, ns, parent), wanted)
        cut["post"] = outcomes
        cuts.append(cut)
        factory = engine.day(day, lambda dt, m, c, frames=frames: frames.get(c, ()))
        for name, tickets in pending.items():
            executor = factory()
            for i in tickets:
                queues[name].schedule(i, executor.research(i), outcomes[i.code])
    if am.has_extra(pre) or am.has_extra(post):
        raise ValueError("extra feed keys")
    for name in pools:
        trace[name].extend(queues[name].advance(events.relay.DAY))
    expected = feed.mark(src, d, pins, previous, init, market, round(seed.cash * 100))
    accounts = am.finish_accounts(queues)
    return accounts, cuts, trace, expected


def play(inputs, api, engine, d, states, init, seed, previous, verified, score_slice):
    day = d.isoformat()
    proof = verified[-1]
    rows, sources = score_slice
    native, coverage = scores.pools(rows)
    pools, unavailable = decide(states, native)
    accounts, cuts, trace, expected = settle(
        inputs.market,
        api,
        engine,
        d,
        states,
        init,
        seed,
        previous,
        verified,
        rows,
        pools,
        scores.ranking,
    )
    base = accounts["off"]["state"]
    if (
        round(base["nav"] * 100) != expected
        or base["shares"] != seed.shares
        or base["free"] != seed.cash
    ):
        raise ArithmeticError("baseline mismatch")
    summaries = {}
    for name, a in accounts.items():
        m = a["metrics"]
        summaries[name] = dict(
            m,
            ledger_rejections=dict(
                Counter(o["reject"] for o in a["orders"] if o["reject"])
            ),
            execution=dict(
                Counter(o["reason"] for o in a["orders"] if not o["reject"])
            ),
        )
        if name == "off":
            continue
        plan = cuts[0]["plans"][name]
        for tier in ("head", "tail"):
            planned = {c: r for c, r in plan["ranking"].items() if r["tier"] == tier}
            orders = [
                o
                for o in a["orders"]
                if o["kind"] == "open" and o["code"] in planned and not o["reject"]
            ]
            summaries[name][tier] = {
                "slots": len(planned),
                "submitted": len(orders),
                "requested": sum(o["qty"] for o in orders),
                "filled": sum(o["confirmed_qty"] for o in orders),
                "filled_orders": sum(o["confirmed_qty"] > 0 for o in orders),
                "gross": math.fsum(o["gross"] for o in orders),
                "fees": math.fsum(o["fee"] for o in orders),
                "remaining": sum(
                    leg["remaining_shares"]
                    for leg in a["state"]["legs"].values()
                    if leg["open_date"] == day and leg["code"] in planned
                ),
                "rejects": dict(
                    Counter(r["reject"] for r in planned.values() if r["reject"])
                ),
            }
    comparisons = {
        k: bridge(summaries[l], summaries[r])
        if l in accounts and r in accounts
        else None
        for k, (l, r) in PAIRS.items()
    }
    summary = {
        "date": day,
        "accounts": summaries,
        "unavailable": unavailable,
        "coverage": coverage,
        "roster": proof,
        "mode": "common"
        if len(pools) == 2
        else "native_unpaired"
        if pools
        else "off_only",
        "comparisons": comparisons,
        "score_partition": inputs.score_pins[day],
        "raw_common_pool": None
        if proof["excluded"] or not rows
        else len(native["T"] & native["D"]),
        "raw_common_gap": "no_signed_excluded_scores" if proof["excluded"] else None,
        "common_pool": len(native["T"] & native["D"]) if rows else None,
        "boards": {k: p["boards"] for k, p in cuts[0]["plans"].items()},
    }
    return {
        "accounts": accounts,
        "summary": summary,
        "cuts": cuts,
        "updates": trace,
        "sources": sources,
        "scores": rows,
    }


def revision(api, engine):
    files = [Path(module.__file__) for module in (events.relay, continuous_sizing)]
    code = {p.name: feed.prior.digest(p) for p in files}
    return {
        "modules": native_gate.revision(),
        "extra": code,
        "reader": api.pair.reader_revision(),
        "binary": engine.binary_sha256,
    }


def paired(inputs, root, engine, *, injected=None):
    """Return the four-session report and dates computed in this invocation."""
    src = inputs.market
    api = scores.readers(inputs, injected)
    for pins in (src.days, inputs.score_pins, inputs.usable_pins, inputs.pair_pins):
        if set(pins) != set(feed.DAYS):
            raise ValueError("four daily pins required")
    root = Path(root).resolve()
    if any(
        root.is_relative_to(p.resolve())
        for p in (
            src.valuation_root,
            src.roster_root,
            src.feed_root,
            inputs.usable_root,
            inputs.score_root,
        )
    ):
        raise ValueError("read-only inputs")
    root.mkdir(parents=True, exist_ok=True)
    init, seed = feed.initialize(src)
    states = {k: account.initial(seed) for k in ("off", "D", "T")}
    version = revision(api, engine)
    previous = src.initial_sha256
    chain = run.digest([LABEL, src.synthetic, previous, version])
    days = []
    replay = []
    for d in valuation.DECISIONS:
        day = d.isoformat()
        verified = scores.verify(inputs, api, d, init)
        pins = {
            "market": src.pins(day),
            "score": inputs.score_pins[day],
            "usable": inputs.usable_pins[day],
            "pair": inputs.pair_pins[day],
        }
        identity = run.digest([chain, day, pins, verified[-1]])
        score_slice = scores.load_scores(inputs, day, verified[1])
        path = root / (day + ".json")
        if not path.exists():
            body = play(
                inputs,
                api,
                engine,
                d,
                states,
                init,
                seed,
                previous,
                verified,
                score_slice,
            )
            body.update(LABEL, synthetic=src.synthetic, identity=identity, pins=pins)
            run.publish(path, body)
            replay.append(day)
        doc = json.loads(path.read_bytes(), object_pairs_hook=feed.prior.unique)
        body = doc["body"]
        if (
            doc["sha256"] != run.digest(body)
            or body["identity"] != identity
            or body["summary"]["date"] != day
            or body["pins"] != pins
        ):
            raise ValueError("invalid checkpoint or changed input")
        chain = doc["sha256"]
        previous = pins["market"]["end"]
        states = {k: a["state"] for k, a in body["accounts"].items()}
        days.append(dict(body["summary"], sha256=chain))
    totals = {}
    for name in PAIRS:
        items = [day["comparisons"][name] for day in days]
        if any(item is None for item in items):
            totals[name] = None
            continue
        net = math.fsum(item["net_rmb"] for item in items)
        totals[name] = {
            "days": len(days),
            "common_days": sum(day["mode"] == "common" for day in days),
            "external_flow_diff_rmb": math.fsum(
                x["external_flow_diff_rmb"] for x in items
            ),
            "net_fen": sum(x["net_fen"] for x in items),
            "return_effect_fen": sum(x["return_effect_fen"] for x in items),
            "capital_effect_fen": sum(x["capital_effect_fen"] for x in items),
            "net_rmb": net,
            "fixed_bp": net / 10000,
            "daily_mean_bp": net / 10000 / len(days),
            "daily_mean_rmb": net / len(days),
            "mean_return_diff_bp": math.fsum(x["return_diff_bp"] for x in items)
            / len(days),
        }
    receipt = dict(
        LABEL,
        synthetic=src.synthetic,
        initial_sha256=src.initial_sha256,
        version=version,
        days=days,
        totals=totals,
    )
    run.publish(root / "receipt.json", receipt)
    return receipt, replay
