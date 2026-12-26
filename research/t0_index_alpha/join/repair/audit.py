"""Read-only attribution of old morning repair requests. No execution or quote repair."""

import itertools
from collections import Counter
from pathlib import Path

from research.t0_index_alpha.ledger import events, run

from .. import agreement as am
from .. import agreement_feed as feed
from .. import score_feed as sf
from ..reconcile import read, require

AUDIT = "6f66bb6fa7cacfd13bb5624ca0cfd5e7becff46f6691463fc860516cdbe46455"
REVISION = "42b0c125064a51a51a06a99b0bbfa62ee9a0570d"
OLD = tuple(f"{rule}_{arm}" for rule in ("board", "venue") for arm in "DMT")


def reference(folder):
    folder = Path(folder)
    audit = read(folder / "audit-active-w6.json", AUDIT)
    k = "join-w11-verified.json"
    verified = read(folder / k, audit["pins"][k])
    require(
        verified["sha"] == audit["source"] == REVISION
        and verified["receipt_sha256"] == audit["receipt_sha"]
        and verified["trading_eligible"] is False,
        "reference version",
    )
    days = verified["days"]
    require([d["date"] for d in days] == list(feed.DAYS), "reference calendar")
    gaps = {}
    for prev, day in itertools.pairwise(days):
        gaps[day["date"]] = {
            name: prev["accounts"][name]["remaining_shares"]
            - day["accounts"][name]["repair"]["requested"]
            for name in OLD
        }
    total = sum(sum(x.values()) for x in gaps.values())
    require(
        gaps == audit["prior_unsubmitted_shares_by_scenario"] and total == 18200,
        "reference gaps",
    )
    return {
        "audit_sha256": AUDIT,
        "receipt_sha256": audit["receipt_sha"],
        "paired_sha256": verified["files"]["paired/receipt.json"],
        "gaps": gaps,
        "total": total,
        "by_day": {day: sum(counts.values()) for day, counts in gaps.items()},
        "orders_sent": 0,
        "trading_eligible": False,
        "formal_days": 0,
        "misclassified_shares": None,
        "scope": "aggregate_only",
    }


def inspect_pre(inputs, api, d, verified, old):
    """Consume the complete signed pre stream independently of the account run."""
    day = d.isoformat()
    src = inputs.market
    stream = iter(api.pair.read_pre(src.feed_root, day, src.pins(day)["pre"]))
    raw = {}
    counts = Counter()
    for index, ns in enumerate(feed.CUTS):
        rows = list(sf.bound_batch(api, d, ns, *verified[:2], stream))
        original, used = feed.snapshot(rows)
        require(
            run.digest(original) == run.digest(old["cuts"][index]["quotes"]),
            "old pre evidence",
        )
        if index:
            continue
        for row in rows:
            if row["exchange"] != "XSHE":
                continue
            code = row["code"]
            b, reason = (
                feed.book(row, row["book"], True)
                if row["book"] is not None
                else (None, "missing_book")
            )
            status = row["reason"]
            if status not in ("ok", "neutral") and b is not None:
                counts["abnormal_with_valid_book"] += 1
                if code not in used:
                    counts["valid_book_suppressed"] += 1
            raw[code] = (b, reason, status, code in used)
    require(not am.has_extra(stream), "extra pre keys")
    return raw, dict(counts)


def classify(leg, qty, sent, pre, market, shares, plan, rejected=False):
    """Disjoint quantities. A valid final frame alone cannot establish a fill."""
    require(0 <= sent <= qty, "repair quantity")
    gap = qty - sent
    code = leg["code"]
    if pre is None or plan is None or plan["closable"] != qty or plan["code"] != code:
        return {"unproven": gap}
    b, problem, status, used = pre
    if b is None:
        require(not sent, "unbacked repair")
        return {"no_book" if problem == "missing_book" else "invalid_book": gap}
    quote = am.terms(market, b, "sell")
    if not quote:
        require(not sent, "unbacked repair")
        if code not in market.up or code not in market.down:
            return {"unproven": gap}
        return {"no_bid" if not b.bids[0][1] else "price_limit": gap}
    _, _, depth = quote
    legal = events.legal_close_quantity(
        market="XSHE",
        board=events.relay.infer_board(code),
        side="sell",
        filled_shares=min(qty, depth),
        sellable_shares=shares,
    )
    allowed = legal.close_shares
    require(sent <= allowed and (used or not sent), "inadmissible repair")
    leftover = allowed - sent
    if used:
        require(plan["planned"] == allowed and plan["depth"] == depth, "legacy sizing")
        other = "other_restriction" if rejected else "unproven"
    else:
        require(plan["planned"] == 0, "suppressed ticket")
        other = (
            "signal_blocked_valid_book"
            if status in ("same_r", "invalid_clock", "missing_clock", "invalid_depth")
            else "unproven"
        )
    return {
        "depth": qty - min(qty, depth),
        "lot": min(qty, depth) - allowed,
        other: leftover,
    }


def explain(prior, plan, acct, raw, market):
    exits = {row["leg_id"]: row for row in plan["exits"]}
    requests = {
        i["leg_id"]: i["qty"] for i in plan["submitted"] if i["kind"] == "repair"
    }
    submitted = {
        i["order_id"]: (i["leg_id"], i["code"], i["qty"])
        for i in plan["submitted"]
        if i["kind"] == "repair"
    }
    repairs = [o for o in acct["orders"] if o["kind"] == "repair"]
    accepted = [o for o in repairs if not o["reject"]]
    rejected = {o["leg_id"]: o["reject"] for o in repairs if o["reject"]}
    require(
        len({o["leg_id"] for o in repairs}) == len(repairs)
        and len(requests) == sum(i["kind"] == "repair" for i in plan["submitted"]),
        "duplicate repair",
    )
    require(
        len(exits) == len(plan["exits"])
        and len(accepted) == len(requests)
        and {o["order_id"]: (o["leg_id"], o["code"], o["qty"]) for o in accepted}
        == submitted
        and {o["leg_id"]: o["qty"] for o in accepted} == requests
        and all(
            o["leg_id"] in prior["legs"]
            and prior["legs"][o["leg_id"]]["code"] == o["code"]
            for o in repairs
        )
        and requests.keys() <= prior["legs"].keys(),
        "repair tickets",
    )
    causes = Counter()
    signals = Counter()
    book_issues = Counter()
    seen = set()
    prior_qty = gap_codes = conflict_qty = 0
    for key, leg in prior["legs"].items():
        c = leg["code"]
        require(c not in seen and leg["side"] == "buy", "single buy-first carry")
        seen.add(c)
        qty = leg["remaining_shares"]
        sent = requests.get(key, 0)
        prior_qty += qty
        gap = qty - sent
        gap_codes += int(gap > 0)
        pre = raw.get(c)
        parts = classify(
            leg,
            qty,
            sent,
            pre,
            market,
            prior["shares"].get(c, 0),
            exits.get(key),
            key in rejected,
        )
        require(sum(parts.values()) == gap and min(parts.values()) >= 0, "repair split")
        causes.update(parts)
        if gap and pre:
            b, problem, status, used = pre
            book_issues[problem or "valid"] += gap
            if b is not None and status not in ("ok", "neutral"):
                signals[status] += gap
                if not used:
                    conflict_qty += gap
    requested = sum(requests.values())
    require(
        prior_qty - requested == sum(causes.values())
        and requested == acct["metrics"]["repair"]["requested"],
        "gap identity",
    )
    return {
        "prior_qty": prior_qty,
        "requested": requested,
        "gap": sum(causes.values()),
        "gap_codes": gap_codes,
        "reasons": dict(+causes),
        "book_status": dict(book_issues),
        "abnormal_with_valid_book": dict(signals),
        "ledger_rejections": dict(Counter(rejected.values())),
        "suppressed_with_valid_book": conflict_qty,
        "actual_missed_fills": None,
    }


def check_shares(prior, acct):
    state = acct["state"]
    positions = Counter(prior["shares"])
    balances = {k: v["remaining_shares"] for k, v in prior["legs"].items()}
    symbols = {k: v["code"] for k, v in prior["legs"].items()}
    filled = Counter()
    orders = set()
    prior_codes = {v["code"] for v in prior["legs"].values()}
    for o in acct["orders"]:
        code, key, kind = o["code"], o["leg_id"], o["kind"]
        n = o["confirmed_qty"]
        require(
            o["order_id"] not in orders
            and kind in ("open", "close", "repair")
            and type(n) is int
            and type(o["qty"]) is int
            and o["qty"] > 0
            and 0 <= n <= o["qty"]
            and o["side"] == ("buy" if kind == "open" else "sell"),
            "order",
        )
        orders.add(o["order_id"])
        if o["reject"]:
            require(n == 0, "rejected fill")
            continue
        require(
            type(o["cancelled"]) is int
            and n + o["cancelled"] == o["qty"]
            and n == sum(p["qty"] for p in o["report"]["fills"])
            and all(
                type(p["qty"]) is int and p["qty"] > 0 for p in o["report"]["fills"]
            ),
            "quantity",
        )
        if kind == "open":
            require(key not in balances and code not in prior_codes, "open identity")
            balances[key] = n
            symbols[key] = code
            positions[code] += n
        else:
            require(
                symbols.get(key) == code
                and (key in prior["legs"]) == (kind == "repair")
                and o["qty"] <= balances[key],
                "close identity",
            )
            balances[key] -= n
            positions[code] -= n
        filled[kind] += n
    expected = {k: (symbols[k], n) for k, n in balances.items() if n}
    observed = {k: (v["code"], v["remaining_shares"]) for k, v in state["legs"].items()}
    require(
        positions == Counter(state["shares"])
        and expected == observed
        and all(v["side"] == "buy" for v in state["legs"].values()),
        "cross-day shares",
    )
    remaining = sum(balances.values())
    require(
        remaining == acct["metrics"]["remaining_shares"]
        and all(
            filled[k] == acct["metrics"][k]["filled"]
            for k in ("open", "close", "repair")
        ),
        "share totals",
    )
    return {
        "opened": filled["open"],
        "closed": filled["close"],
        "repaired": filled["repair"],
        "remaining": remaining,
    }


def audit_day(day, prior, old, raw, market):
    """One day of six original paths. No decision, order or balance is modified."""
    require(
        old["summary"]["date"] == market.date == day
        and old["cuts"][0]["decision_ns"] == feed.CUTS[0],
        "day",
    )
    result = {}
    for name in OLD:
        before = prior[name]
        acct = old["accounts"][name]
        require(
            acct["state"]["date"] == day
            and (
                before["date"] == feed.prior.PRIOR[day]
                or (
                    day == feed.DAYS[0]
                    and before["date"] is None
                    and not before["legs"]
                )
            ),
            "state date",
        )
        plan = old["cuts"][0]["plans"][name]
        row = explain(before, plan, acct, raw, market)
        row.update(check_shares(before, acct))
        row["unfilled_after_request"] = row["requested"] - row["repaired"]
        require(
            row["unfilled_after_request"] >= 0
            and row["prior_qty"] - row["repaired"]
            == row["gap"] + row["unfilled_after_request"],
            "repair bridge",
        )
        require(
            row["prior_qty"] + row["opened"] - row["closed"] - row["repaired"]
            == row["remaining"],
            "share bridge",
        )
        result[name] = row
    return result


def publish(path, summary):
    """A completed day is immutable. Recheck content on resume."""
    require(not path.is_symlink(), "output link")
    if path.exists():
        require(read(path, body_sha=run.digest(summary)) == summary, "resume identity")
        return False
    run.publish(path, summary)
    return True


def inspect_series(inputs, baseline, output, *, receipt_pin, expected, injected=None):
    """Use existing signed W11 partitions in place. A single writer publishes counts only."""
    from research.t0_index_alpha.capacity import valuation

    from .. import native_gate

    src = inputs.market
    api = sf.readers(inputs, injected)
    baseline, output = Path(baseline).resolve(), Path(output).resolve()
    require(
        not any(
            output.is_relative_to(p.resolve()) or p.resolve().is_relative_to(output)
            for p in (
                baseline,
                src.feed_root,
                src.roster_root,
                src.valuation_root,
                inputs.usable_root,
            )
        ),
        "input overlap",
    )
    if not src.synthetic:
        require(
            expected["audit_sha256"] == AUDIT
            and receipt_pin == expected["paired_sha256"],
            "legacy binding",
        )
    receipt = read(baseline / "receipt.json", external=receipt_pin)
    require(
        receipt["synthetic"] is src.synthetic
        and receipt["trading_eligible"] is False
        and receipt["initial_sha256"] == src.initial_sha256
        and [r["date"] for r in receipt["days"]] == list(feed.DAYS),
        "receipt",
    )
    initial, seed = feed.initialize(src)
    prior = {n: {"date": None, "legs": {}, "shares": seed.shares} for n in OLD}
    version = run.digest(
        [
            {
                k: feed.prior.digest(Path(__file__).with_name(k))
                for k in ("audit.py", "__main__.py", "__init__.py")
            },
            native_gate.revision(),
            api.pair.reader_revision(),
        ]
    )
    output.mkdir(parents=True, exist_ok=True)
    days = []
    computed = []
    previous = None
    for d, record in zip(valuation.DECISIONS, receipt["days"], strict=True):
        day = d.isoformat()
        old = read(baseline / (day + ".json"), body_sha=record["sha256"])
        require(
            old["synthetic"] is src.synthetic
            and old["pins"][0] == src.pins(day)
            and old["pins"][2:] == [inputs.usable_pins[day], inputs.pair_pins[day]],
            "day pins",
        )
        verified = sf.verify(inputs, api, d, initial)
        raw, counts = inspect_pre(inputs, api, d, verified, old)
        checks = audit_day(day, prior, old, raw, verified[2])
        if expected is not None:
            require(
                {n: r["gap"] for n, r in checks.items()}
                == expected["gaps"].get(day, dict.fromkeys(OLD, 0)),
                "expected gap",
            )
        item = {
            "date": day,
            "prior_sha256": previous,
            "old_sha256": record["sha256"],
            "pre": counts,
            "accounts": checks,
            "synthetic": src.synthetic,
            "receipt_sha256": receipt_pin,
            "version": version,
        }
        if publish(output / (day + ".json"), item):
            computed.append(day)
        prior = {name: old["accounts"][name]["state"] for name in OLD}
        previous = record["sha256"]
        days.append(item)
    causes = Counter()
    for item in days:
        for row in item["accounts"].values():
            causes.update(row["reasons"])
    report = {
        "days": days,
        "reasons": dict(causes),
        "unsubmitted": sum(causes.values()),
        "suppressed_with_valid_book": sum(
            row["suppressed_with_valid_book"]
            for item in days
            for row in item["accounts"].values()
        ),
        "aggregate_reference": expected,
        "synthetic": src.synthetic,
        "missed_fills": None,
        "trading_eligible": False,
        "formal_days": 0,
        "orders_sent": 0,
    }
    publish(output / "receipt.json", report)
    return report, computed
